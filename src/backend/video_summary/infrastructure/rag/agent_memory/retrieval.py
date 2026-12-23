"""Agent RAG 检索服务（SeriesRetrievalService）与文档构建工具集合。

本模块是 RAG 子系统的核心：
- `SeriesRetrievalService`：管理 LanceDB 上的 RAG 索引并对外提供检索；
  支持全量刷新、单视频 upsert、按系列/视频删除，以及基于 LanceDB
  metadata 过滤的混合检索（可选 BGE 重排序）；
- `MetaStateReader`：把工作区内的视频/系列元数据序列化成 Agent 工具
  可直接消费的字典；
- 一组内部辅助函数负责把工作区制品（总结、转写、笔记、知识卡）转写为
  `RetrievalDocument` 并按 series signature 维持增量一致性。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import hashlib
import json
import logging
from pathlib import Path
from shutil import copyfile
from threading import RLock, Thread

import lancedb
import pyarrow as pa
from llama_index.core import Document, Settings, StorageContext, VectorStoreIndex
from llama_index.core.ingestion import run_transformations
from llama_index.core.schema import MetadataMode
from llama_index.core.vector_stores.utils import metadata_dict_to_node, node_to_metadata_dict
from llama_index.core.embeddings import MockEmbedding
from llama_index.core.vector_stores import FilterCondition, FilterOperator, MetadataFilter, MetadataFilters
from llama_index.vector_stores.lancedb import LanceDBVectorStore

from backend.video_summary.library.note_images import readable_note_content
from backend.video_summary.infrastructure.config.settings import (
    AgentRetrievalSettings,
    DEFAULT_AGENT_RETRIEVAL_MAX_HITS,
    DEFAULT_AGENT_RETRIEVAL_RERANK_ENABLED,
    apply_runtime_env_overrides,
    load_settings,
)
from backend.video_summary.infrastructure.rag.agent_memory.fastembed_adapter import build_fastembed_embedding
from backend.video_summary.infrastructure.rag.rag_models import fastembed_model_roots, find_local_fastembed_model
from backend.video_summary.library.ports import VideoLibraryReader

INDEX_SCHEMA_VERSION = 7
INDEX_TABLE_NAME = f"agent_graph_evidence_v{INDEX_SCHEMA_VERSION}"
RERANK_EMBEDDING_MULTIPLIER = 4
LANCEDB_OPTIMIZE_CLEANUP_OLDER_THAN = timedelta(minutes=10)
# Only these metadata fields go into the embedded text. IDs, timings and empty fields made up ~90%
# of the embedding tokens; the video title is left out too, because it repeated on every ~15-char
# transcript chunk (~70% of what remained) and search is already scoped to a series or video.
EMBED_METADATA_KEYS = frozenset({"chapter_title"})
# Bump whenever the embedded text changes, so stored indexes are rebuilt instead of mixing formats.
EMBEDDING_TEXT_FORMAT = 3
LOGGER = logging.getLogger(__name__)
SeriesSignature = tuple[str, ...]
SeriesSignatureMap = dict[str, SeriesSignature]
COMMON_METADATA_DEFAULTS: dict[str, object] = {
    "doc_id": "",
    "series_id": "",
    "video_id": "",
    "title": "",
    "source_type": "",
    "source_family": "",
    "chapter_title": "",
    "start_seconds": None,
    "end_seconds": None,
    "note_id": "",
    "note_source": "",
    "card_id": "",
    "card_kind": "",
    "chapter_id": "",
    "image_filename": "",
}


@dataclass(frozen=True)
class RetrievalDocument:
    """写入 LanceDB 的一条检索文档（`text` + `metadata` 的不可变组合）。

    Attributes:
        text: 被嵌入与检索的正文。
        metadata: 与文档一同写入 LanceDB 的 metadata（用于过滤与引用回溯）。
    """

    text: str
    metadata: dict[str, object]


class SeriesRetrievalService:
    """工作区级 RAG 检索服务（基于 LanceDB + LlamaIndex）。

    业务目的：在 series scope 下回答用户问题时，先从工作区所有视频的总结/
    转写/笔记/知识卡中召回相关证据片段，并按需附上时间戳、章节标题等引用
    信息供前端回放与证据展示使用。

    关键不变量：
        - 索引 schema 版本由 `INDEX_SCHEMA_VERSION` 控制；表名
          `INDEX_TABLE_NAME` 携带版本号，跨版本天然隔离；
        - 索引变更后仅更新进程内签名；进程重启或索引不可用时从 SQL
          Workspace 的当前内容重建，不将签名写入本地文件；
        - 写入/删除均通过 `self._index_lock`（`RLock`）串行化，保证并发安全；
        - `search` 走的是 `_require_index` 兜底链：未构建则尝试加载持久化
          索引；都拿不到则触发 `refresh_series` 并最终要求调用方先做刷新。
    """

    def __init__(
        self,
        *,
        workspace: VideoLibraryReader,
        db_uri: str,
        embed_model=None,
        reranker=None,
        rerank_enabled: bool | None = None,
        root_dir: Path | None = None,
        schedule_refresh=None,
        index_location=None,
        model_http_client=None,
    ) -> None:
        """注入工作区读取端口、数据库 URI、embedding/重排序模型与配置目录。

        Args:
            workspace: 用于读取总结/转写/笔记/知识卡等制品。
            db_uri: LanceDB 数据库目录 URI。
            embed_model: 可选的 embedding 模型；为 `None` 时根据 `root_dir`
                自动构造（默认走 `fastembed`/`BAAI/bge-small-zh-v1.5`）。
            reranker: 可选的语义重排序打分器（实现 `SemanticScorer`）。
            rerank_enabled: 重排序开关显式覆盖；为 `None` 时读 settings.toml 默认值。
            root_dir: 项目根目录；为 `None` 时使用默认 embedding 与默认运行时设置。
        """
        self._index_location = index_location
        self._schedule_refresh = schedule_refresh
        self._workspace = workspace
        self._db_uri = db_uri
        self._root_dir = root_dir
        if root_dir is None:
            self._embedding_profile = {"model": str(getattr(embed_model, "model_name", "mock")),
                "text_format": EMBEDDING_TEXT_FORMAT}
        else:
            self._embedding_profile = build_embedding_profile(
                load_settings(root_dir / "config" / "settings.toml", root_dir).agent_retrieval)
        self._embed_model = embed_model or _build_default_embed_model(root_dir, model_http_client)
        self._reranker = reranker
        self._rerank_enabled_override = rerank_enabled
        self._index: VectorStoreIndex | None = None
        self._series_signatures: SeriesSignatureMap | None = None
        self._index_lock = RLock()

    def invalidate(self) -> None:
        """丢弃内存中的索引与 signature 缓存，迫使下一次访问重新构建/加载。"""
        with self._index_lock:
            self._index = None
            self._series_signatures = None

    def refresh(self) -> None:
        """`refresh_all` 的便捷别名，用于与 `WorkspaceIndexRefresher` 接口对齐。"""
        self.refresh_all()

    def refresh_all(self) -> None:
        """全量重建工作区级 RAG 索引（清空 LanceDB 表并按当前工作区内容重新写入）。"""
        with self._index_lock:
            self._index = None
            self._series_signatures = None
            self._rebuild_index()

    def refresh_series(self, series_id: str) -> None:
        """重建指定系列的索引行（不影响其他系列）。

        若目标表尚未创建则用 `overwrite` 模式写入；否则先按 series 删除
        再以 `append` 模式补回。最终刷新该系列的 signature 并触发缓存失效。

        Args:
            series_id: 目标系列 ID。
        """
        with self._index_lock:
            if not _table_exists(self._db_uri, INDEX_TABLE_NAME):
                documents = _build_documents_for_series(self._workspace, series_id=series_id)
                if documents:
                    self._write_documents(documents, mode="overwrite")
                self._write_series_signature(series_id)
                self.invalidate()
                return
            reuse = self._existing_vectors(_series_rows_where(series_id))
            self._delete_series_rows(series_id=series_id)
            documents = _build_documents_for_series(self._workspace, series_id=series_id)
            if documents:
                self._append_documents(documents, reuse=reuse)
            self._write_series_signature(series_id)
            self.invalidate()

    def refresh_incremental(self, source_dir: Path, changes, *, progress=None, check_cancelled=None) -> None:
        """Clone the published snapshot and embed only changed video content."""
        with self._index_lock:
            source_profile = json.loads((source_dir / "embedding-profile.json").read_text(encoding="utf-8"))
            if source_profile != self._embedding_profile or not _table_exists(str(source_dir), INDEX_TABLE_NAME):
                self._rebuild_index()
                return
            signatures = _read_signature_file(str(source_dir), INDEX_TABLE_NAME)
            if signatures is None:
                self._rebuild_index()
                return
            source = lancedb.connect(str(source_dir)).open_table(INDEX_TABLE_NAME)
            lancedb.connect(self._db_uri).clone_table(INDEX_TABLE_NAME, source.to_lance().uri)
            copyfile(source_dir / "embedding-profile.json", Path(self._db_uri) / "embedding-profile.json")
            current_series = {series.id: series for series in self._workspace.list_series()}
            for completed, change in enumerate(changes, start=1):
                if check_cancelled is not None:
                    check_cancelled()
                action, series_id = change["action"], change["series_id"]
                series = current_series.get(series_id)
                documents = []
                reuse: dict[str, list[float]] = {}
                if action in {"upsert_video", "delete_video"}:
                    video_id = change["video_id"]
                    video = next((item for item in series.videos if item.id == video_id), None) if series else None
                    signature = _build_video_signature(self._workspace, series, video) if video and action == "upsert_video" else None
                    if signature is None or signature not in signatures.get(series_id, ()):
                        reuse = self._existing_vectors(_video_rows_where(series_id, video_id)) if signature is not None else {}
                        self._delete_video_rows(series_id=series_id, video_id=video_id)
                        if signature is not None:
                            documents = _build_documents_for_video(self._workspace, series_id=series_id, video_id=video_id)
                    entries = [item for item in signatures.get(series_id, ()) if not item.startswith(f"{series_id}:{video_id}:")]
                    if signature is not None:
                        entries.append(signature)
                    if entries:
                        signatures[series_id] = tuple(sorted(entries))
                    else:
                        signatures.pop(series_id, None)
                elif action in {"refresh_series", "delete_series"}:
                    signature = _build_series_signature(self._workspace, series_id) if action == "refresh_series" else ()
                    reuse = self._existing_vectors(_series_rows_where(series_id)) if signature else {}
                    self._delete_series_rows(series_id=series_id)
                    if signature:
                        signatures[series_id] = signature
                        documents = _build_documents_for_series(self._workspace, series_id=series_id)
                    else:
                        signatures.pop(series_id, None)
                else:
                    raise ValueError(f"Unsupported incremental index mutation: {action}")
                if documents:
                    self._append_documents(documents, reuse=reuse)
                if progress is not None:
                    progress("index", 10 + 80 * completed / len(changes),
                        f"正在增量更新 RAG 索引：{completed}/{len(changes)}")
            _write_signature_file(self._db_uri, INDEX_TABLE_NAME, signatures)
            self.invalidate()

    def upsert_video(self, series_id: str, video_id: str) -> None:
        """把单个视频的制品加入或更新到 RAG 索引（增量 upsert）。

        若索引尚未具备增量条件（表不存在或 signature 缺失），自动降级为
        整系列重建；否则先删除该视频的旧行，再追加新生成的文档并更新
        signature。

        Args:
            series_id: 所属系列 ID。
            video_id: 视频唯一 ID。
        """
        with self._index_lock:
            if not self._is_incremental_mutation_ready():
                self.refresh_series(series_id)
                return
            reuse = self._existing_vectors(_video_rows_where(series_id, video_id))
            self._delete_video_rows(series_id=series_id, video_id=video_id)
            documents = _build_documents_for_video(self._workspace, series_id=series_id, video_id=video_id)
            if documents:
                self._append_documents(documents, reuse=reuse)
            self._finalize_incremental_mutation(series_id)

    def delete_video(self, series_id: str, video_id: str) -> None:
        """从 RAG 索引中删除单个视频的全部行，索引未就绪时降级为整系列重建。

        Args:
            series_id: 所属系列 ID。
            video_id: 视频唯一 ID。
        """
        with self._index_lock:
            if not self._is_incremental_mutation_ready():
                self.refresh_series(series_id)
                return
            self._delete_video_rows(series_id=series_id, video_id=video_id)
            self._finalize_incremental_mutation(series_id)

    def delete_series(self, series_id: str) -> None:
        """从 RAG 索引中删除整个系列的所有行，并尝试对 LanceDB 表做合并清理。

        Args:
            series_id: 目标系列 ID。
        """
        with self._index_lock:
            if not self._is_incremental_mutation_ready():
                self._remove_series_signature(series_id)
                return
            self._delete_series_rows(series_id=series_id)
            self._finalize_incremental_mutation(series_id)
            try:
                _optimize_lancedb_table(self._db_uri, INDEX_TABLE_NAME)
            except Exception:
                LOGGER.exception("lancedb table optimize failed after deleting series %s", series_id)

    def search(
        self,
        *,
        scope_type: str,
        series_id: str,
        video_id: str,
        query: str,
        target_source: str,
        source_tags: list[str] | None = None,
        expand_context: bool,
        context_window_seconds: int,
        max_hits: int | None,
    ) -> dict[str, object]:
        """对查询执行 RAG 检索并返回排序后的证据列表。

        处理流程：
            1. 在锁内确保索引已加载/已刷新；
            2. 根据 scope_type/series_id/video_id/target_source/source_tags
               构建 LlamaIndex MetadataFilters；
            3. 调用 retriever 召回 `max_hits * RERANK_EMBEDDING_MULTIPLIER`
               条候选（启用 rerank 时放大 4 倍）；
            4. 对转写类命中按 `context_window_seconds` 扩展窗口文本；
            5. 可选用 BGE reranker 重排；最终截取 top-K 并附 `evidence_id`。

        Args:
            scope_type: 检索作用域（`series` / `video`）。
            series_id: 所属系列 ID。
            video_id: 视频 ID（`scope_type == "video"` 时参与过滤）。
            query: 用户查询字符串。
            target_source: 主来源（`summary` / `transcript` / 其他），
                影响 source_family 默认过滤。
            source_tags: 额外来源标签（`summary` / `transcript` / `notes` /
                `cards`），为空时按 `target_source` 推导。
            expand_context: 是否对转写命中按窗口扩展前后文。
            context_window_seconds: 转写命中扩展窗口的秒数。
            max_hits: 最大返回命中数；为 `None` 时读 settings 默认值。

        Returns:
            含 `hits` 列表与查询上下文的字典；每条 hit 含 `doc_id` /
            `video_id` / `title` / `source_type` / `start_seconds` /
            `end_seconds` / `score` / `text` / `evidence_id` 等字段。
        """
        with self._index_lock:
            index = self._require_index(series_id)
            final_max_hits = self._resolve_final_max_hits(max_hits)
            rerank_enabled = self._resolve_rerank_enabled()
            embedding_top_k = (
                final_max_hits * RERANK_EMBEDDING_MULTIPLIER
                if rerank_enabled and self._reranker is not None
                else final_max_hits
            )
            retriever = index.as_retriever(
                similarity_top_k=embedding_top_k,
                filters=_build_filters(
                    scope_type=scope_type,
                    series_id=series_id,
                    video_id=video_id,
                    target_source=target_source,
                    source_tags=source_tags or [],
                ),
            )
            nodes = retriever.retrieve(query)
        active_resources = {series.id: {video.id for video in series.videos} for series in self._workspace.list_series()}
        hits: list[dict[str, object]] = []
        for item in nodes:
            metadata = dict(getattr(item.node, "metadata", {}) or {})
            if metadata.get("video_id") not in active_resources.get(metadata.get("series_id"), set()):
                continue
            hit = {
                "doc_id": str(metadata.get("doc_id", "")),
                "series_id": str(metadata.get("series_id", "")),
                "video_id": str(metadata.get("video_id", "")),
                "title": str(metadata.get("title", "")),
                "source_type": str(metadata.get("source_type", "")),
                "source_family": str(metadata.get("source_family", "")),
                "score": float(item.score or 0.0),
                "start_seconds": metadata.get("start_seconds"),
                "end_seconds": metadata.get("end_seconds"),
                "chapter_title": metadata.get("chapter_title"),
                "text": item.node.get_content(),
                "snippet": item.node.get_content(),
            }
            if hit["source_type"] == "transcript_chunk" and expand_context:
                hit = _expand_transcript_hit(
                    workspace=self._workspace,
                    series_id=series_id,
                    video_id=hit["video_id"],
                    hit=hit,
                    context_window_seconds=context_window_seconds,
                )
            hits.append(hit)

        if rerank_enabled and self._reranker is not None and hits:
            rerank_scores = self._reranker.score(
                query=query,
                texts=[str(hit.get("text", "")) for hit in hits],
            )
            scored_hits = [
                (
                    float(rerank_scores[index]) if index < len(rerank_scores) else 0.0,
                    hit,
                )
                for index, hit in enumerate(hits)
            ]
            scored_hits.sort(key=lambda item: (-item[0], str(item[1]["video_id"]), str(item[1]["source_type"])))
            hits = [hit for _, hit in scored_hits]
        else:
            hits.sort(key=lambda item: (-float(item["score"]), str(item["video_id"]), str(item["source_type"])))
        hits = hits[:final_max_hits]
        for index, hit in enumerate(hits, start=1):
            hit["evidence_id"] = f"e{index}"

        return {
            "scope_type": scope_type,
            "series_id": series_id,
            "video_id": video_id,
            "query": query,
            "target_source": target_source,
            "source_tags": list(source_tags or []),
            "hits": hits,
        }

    def default_max_hits(self) -> int:
        """返回 settings 中配置的默认 `max_hits`（供接口对外暴露）。"""
        return self._load_runtime_retrieval_settings().max_hits

    def _get_or_build_index(self) -> VectorStoreIndex:
        """按"signature 没变则复用，有变则重建"的策略返回可用索引。

        流程：先比内存里缓存的 `series_signatures`，未命中再尝试从 LanceDB
        加载现有索引，失败则触发 `_rebuild_index`。
        """
        signatures = _build_series_signatures(self._workspace)
        if self._index is not None and self._series_signatures == signatures:
            return self._index
        loaded = self._try_load_existing_index()
        if loaded is not None:
            self._index = loaded
            self._series_signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
            return loaded
        return self._rebuild_index()

    def _require_index(self, series_id: str) -> VectorStoreIndex:
        if self._schedule_refresh is not None:
            location = self._index_location() if self._index_location is not None else self._db_uri
            if location is None:
                self._schedule_refresh()
                raise RuntimeError("RAG index is not ready; refresh has been queued.")
            self._db_uri = str(location)
            profile_path = Path(self._db_uri) / "embedding-profile.json"
            if not profile_path.exists() or json.loads(profile_path.read_text(encoding="utf-8")) != self._embedding_profile:
                self._schedule_refresh()
                raise RuntimeError("RAG embedding profile changed; index refresh has been queued.")
            loaded = self._try_load_existing_index()
            if loaded is None:
                self._schedule_refresh()
                raise RuntimeError("RAG index is not ready; refresh has been queued.")
            self._index = loaded
            self._series_signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
            return loaded
        """保证检索时可拿到一个已加载索引；若 signature 过陈旧则异步刷新该系列。

        任何路径下若表与索引都不可用，最终会抛 `RuntimeError` 提示先做刷新。
        """
        if self._index is not None:
            if self._is_series_signature_stale(series_id):
                self._refresh_series_async(series_id)
            return self._index
        loaded = self._try_load_existing_index()
        if loaded is not None:
            self._index = loaded
            self._series_signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
            if self._is_series_signature_stale(series_id):
                self._refresh_series_async(series_id)
            return loaded
        self.refresh_series(series_id)
        if self._index is not None:
            return self._index
        loaded = self._try_load_existing_index()
        if loaded is None:
            raise RuntimeError("Agent retrieval index 尚未就绪，请先执行知识记忆刷新。")
        self._index = loaded
        self._series_signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
        return loaded

    def _rebuild_index(self) -> VectorStoreIndex:
        """以 `overwrite` 模式重建 LanceDB 表并生成新的签名快照。"""
        signatures = _build_series_signatures(self._workspace)
        self._index = self._write_documents(_build_documents(self._workspace), mode="overwrite")
        self._series_signatures = signatures
        _write_signature_file(self._db_uri, INDEX_TABLE_NAME, signatures)
        profile_path = Path(self._db_uri) / "embedding-profile.json"
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        profile_path.write_text(json.dumps(self._embedding_profile, sort_keys=True), encoding="utf-8")
        return self._index

    def _append_documents(self, documents: list[RetrievalDocument], *, reuse: dict[str, list[float]] | None = None) -> None:
        """以 `append` 模式把文档追加到 LanceDB（封装 `_write_documents`）。"""
        self._write_documents(documents, mode="append", reuse=reuse)

    def _existing_vectors(self, where: str) -> dict[str, list[float]]:
        """Map the embedded text of matching rows to their stored vectors.

        Called before rows are deleted for re-insertion, so chunks whose embedded text did not change
        (e.g. the transcript when only knowledge cards were added) keep their vector instead of
        being sent to the embedding API again.
        """
        if not _table_exists(self._db_uri, INDEX_TABLE_NAME):
            return {}
        table = lancedb.connect(self._db_uri).open_table(INDEX_TABLE_NAME)
        vectors: dict[str, list[float]] = {}
        for row in table.to_lance().to_table(filter=where, columns=["vector", "metadata"]).to_pylist():
            try:
                node = metadata_dict_to_node(row["metadata"])
            except (KeyError, TypeError, ValueError):
                continue
            vectors[node.get_content(metadata_mode=MetadataMode.EMBED)] = row["vector"]
        return vectors

    def _write_documents(self, documents: list[RetrievalDocument], *, mode: str,
        reuse: dict[str, list[float]] | None = None) -> VectorStoreIndex:
        """把 `RetrievalDocument` 列表按指定 mode 写入 LanceDB 表；`reuse` 中已有向量的分块不再调用 embedding。"""
        nodes = run_transformations(_to_llama_documents(documents), Settings.transformations)
        pending = []
        for node in nodes:
            vector = (reuse or {}).get(node.get_content(metadata_mode=MetadataMode.EMBED))
            if vector is None:
                pending.append(node)
            else:
                node.embedding = list(vector)
        self._embed_model(pending)
        connection = lancedb.connect(self._db_uri)
        if not nodes and (mode == "overwrite" or not _table_exists(self._db_uri, INDEX_TABLE_NAME)):
            # Nothing to index yet (e.g. a workspace whose only video failed to process). LanceDB cannot
            # create a table without a vector width, so the index stays empty until a document arrives.
            if _table_exists(self._db_uri, INDEX_TABLE_NAME):
                connection.drop_table(INDEX_TABLE_NAME)
            return VectorStoreIndex([], embed_model=self._embed_model, show_progress=False)
        table = None
        if nodes and (mode == "overwrite" or not _table_exists(self._db_uri, INDEX_TABLE_NAME)):
            metadata_schema = pa.Table.from_pylist([
                node_to_metadata_dict(node, remove_text=False, flat_metadata=True) for node in nodes
            ]).schema
            metadata_fields = [pa.field(field.name, pa.float64()) if field.name in {"start_seconds", "end_seconds"}
                else field for field in metadata_schema]
            schema = pa.schema([
                pa.field("id", pa.string()), pa.field("doc_id", pa.string()),
                pa.field("vector", pa.list_(pa.float32(), len(nodes[0].embedding))),
                pa.field("text", pa.string()), pa.field("metadata", pa.struct(metadata_fields)),
            ])
            table = connection.create_table(INDEX_TABLE_NAME, schema=schema, mode="overwrite")
        vector_store = LanceDBVectorStore(
            uri=self._db_uri,
            table_name=INDEX_TABLE_NAME,
            connection=connection,
            table=table,
            mode="append",
        )
        storage_context = StorageContext.from_defaults(vector_store=vector_store)
        return VectorStoreIndex(
            nodes,
            storage_context=storage_context,
            embed_model=self._embed_model,
            show_progress=False,
        )

    def _is_incremental_mutation_ready(self) -> bool:
        """判断索引是否处于"可增量写入"状态（表存在且 signature 文件已落盘）。"""
        return (
            _table_exists(self._db_uri, INDEX_TABLE_NAME)
            and _read_signature_file(self._db_uri, INDEX_TABLE_NAME) is not None
        )

    def _finalize_incremental_mutation(self, series_id: str) -> None:
        """一次增量写入完成后：失效缓存并按当前工作区内容回写该系列 signature。"""
        self.invalidate()
        signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
        current_signature = _build_series_signature(self._workspace, series_id)
        if current_signature:
            signatures[series_id] = current_signature
        else:
            signatures.pop(series_id, None)
        _write_signature_file(self._db_uri, INDEX_TABLE_NAME, signatures)

    def _write_series_signature(self, series_id: str) -> None:
        """按当前工作区内容刷新指定系列的 signature（不改动缓存）。"""
        signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
        current_signature = _build_series_signature(self._workspace, series_id)
        if current_signature:
            signatures[series_id] = current_signature
        else:
            signatures.pop(series_id, None)
        _write_signature_file(self._db_uri, INDEX_TABLE_NAME, signatures)

    def _remove_series_signature(self, series_id: str) -> None:
        """把指定系列从 signature 文件中移除（用于表未就绪时的 fallback 删除）。"""
        signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
        signatures.pop(series_id, None)
        _write_signature_file(self._db_uri, INDEX_TABLE_NAME, signatures)

    def _is_series_signature_stale(self, series_id: str) -> bool:
        """判断指定系列的 signature 是否已陈旧（与工作区当前内容不一致）。

        `series_id` 为空时返回 `False`，避免对未知 scope 误触发刷新。
        """
        if not series_id:
            return False
        stored_signatures = self._series_signatures
        if stored_signatures is None:
            stored_signatures = _read_signature_file(self._db_uri, INDEX_TABLE_NAME) or {}
            self._series_signatures = stored_signatures
        return stored_signatures.get(series_id) != _build_series_signature(self._workspace, series_id)

    def _refresh_series_async(self, series_id: str) -> None:
        """以守护线程异步刷新指定系列的索引（异常仅记录日志、不上抛）。"""
        if not series_id:
            return

        def refresh() -> None:
            try:
                self.refresh_series(series_id)
            except Exception:
                LOGGER.exception("series index refresh failed for %s", series_id)

        Thread(target=refresh, daemon=True).start()

    def _delete_video_rows(self, *, series_id: str, video_id: str) -> None:
        """按 series_id + video_id 精确删除 LanceDB 表中的若干行。"""
        _delete_rows(db_uri=self._db_uri, table_name=INDEX_TABLE_NAME, where=_video_rows_where(series_id, video_id))

    def _delete_series_rows(self, *, series_id: str) -> None:
        """按 series_id 删除 LanceDB 表中的所有匹配行。"""
        _delete_rows(db_uri=self._db_uri, table_name=INDEX_TABLE_NAME, where=_series_rows_where(series_id))

    def _try_load_existing_index(self) -> VectorStoreIndex | None:
        """尝试把 LanceDB 表包装为 LlamaIndex 索引；表不存在时返回 `None`。"""
        if not _table_exists(self._db_uri, INDEX_TABLE_NAME):
            return None
        vector_store = LanceDBVectorStore(
            uri=self._db_uri,
            table_name=INDEX_TABLE_NAME,
        )
        return VectorStoreIndex.from_vector_store(
            vector_store=vector_store,
            embed_model=self._embed_model,
        )

    def _resolve_final_max_hits(self, max_hits: int | None) -> int:
        """把外部 `max_hits` 与运行时默认值归并为最终生效值；<=0 视为非法。"""
        if max_hits is not None:
            if max_hits <= 0:
                raise ValueError("max_hits 必须是正整数。")
            return max_hits
        return self.default_max_hits()

    def _resolve_rerank_enabled(self) -> bool:
        """返回当前生效的 rerank 开关：构造参数 > settings.toml 默认值。"""
        if self._rerank_enabled_override is not None:
            return self._rerank_enabled_override
        return self._load_runtime_retrieval_settings().rerank_enabled

    def _load_runtime_retrieval_settings(self) -> AgentRetrievalSettings:
        """读取 settings.toml 中 `agent_retrieval` 段；`root_dir` 缺失时返回内置默认值。"""
        if self._root_dir is None:
            return AgentRetrievalSettings(
                embedding_provider="fastembed",
                embedding_model="BAAI/bge-small-zh-v1.5",
                embedding_device="cpu",
                embedding_batch_size=8,
                max_hits=DEFAULT_AGENT_RETRIEVAL_MAX_HITS,
                rerank_enabled=DEFAULT_AGENT_RETRIEVAL_RERANK_ENABLED,
            )
        return load_settings(self._root_dir / "config" / "settings.toml", self._root_dir).agent_retrieval


class MetaStateReader:
    """把工作区内的"工具状态"序列化为 Agent 工具可直接消费的字典。

    业务目的：在 series/video scope 下回答关于"工作区里有哪些工具及其状态"
    的问题时，让 LLM 能基于结构化字典判断下一步动作，而不是读原始 JSON。
    """

    def __init__(self, *, workspace: VideoLibraryReader) -> None:
        """注入工作区读取端口。"""
        self._workspace = workspace

    def read(self, *, scope_type: str, series_id: str, video_id: str) -> dict[str, object]:
        """读取并序列化指定 scope 的工具状态。

        Args:
            scope_type: `video` 时取该视频的工具栏；其他值视为 series，
                返回 series 级概览（标题与视频数量）。
            series_id: 所属系列 ID。
            video_id: 视频 ID（仅 `scope_type == "video"` 时使用）。

        Returns:
            `video` scope 返回 `overview`/`knowledge_cards`/`mindmap`/`notes`/
            `preview` 五个工具状态；系列或视频缺失时返回含 `error` 字段的字典。
        """
        if scope_type == "video":
            tools = self._workspace.get_video_workspace_tools(series_id, video_id)
            if tools is None:
                return {
                    "scope_type": scope_type,
                    "series_id": series_id,
                    "video_id": video_id,
                    "error": "video_tools_not_found",
                }
            return {
                "scope_type": scope_type,
                "series_id": series_id,
                "video_id": video_id,
                "overview": _serialize_tool_state(tools.overview),
                "knowledge_cards": _serialize_tool_state(tools.knowledge_cards),
                "mindmap": _serialize_tool_state(tools.mindmap),
                "notes": _serialize_tool_state(tools.notes),
                "preview": _serialize_tool_state(tools.preview),
            }
        series = next((item for item in self._workspace.list_series() if item.id == series_id), None)
        if series is None:
            return {
                "scope_type": scope_type,
                "series_id": series_id,
                "error": "series_not_found",
            }
        return {
            "scope_type": scope_type,
            "series_id": series_id,
            "series_title": series.title,
            "video_count": len(series.videos),
        }


def _build_default_embed_model(root_dir: Path | None, model_http_client=None):
    """根据 `root_dir` 构造默认 embedding 模型。

    `root_dir` 为 `None` 时返回 32 维 `MockEmbedding`（便于无配置环境快速启动）；
    否则按 settings.toml 的 `agent_retrieval` 段构造 FastEmbed embedding。
    """
    if root_dir is None:
        return MockEmbedding(embed_dim=32)
    apply_runtime_env_overrides(root_dir)
    settings = load_settings(root_dir / "config" / "settings.toml", root_dir)
    return _build_embed_model_from_settings(
        retrieval_settings=settings.agent_retrieval,
        cache_dir=fastembed_model_roots(root_dir)[0],
        model_path=find_local_fastembed_model(root_dir, settings.agent_retrieval.embedding_model, "embedding"),
        model_http_client=model_http_client,
    )


def _build_embed_model_from_settings(
    *,
    retrieval_settings: AgentRetrievalSettings,
    cache_dir: Path | None = None,
    model_path: Path | None = None,
    model_http_client=None,
):
    """把 settings 里的 `AgentRetrievalSettings` 转成实际 embedding 模型。

    当前仅支持 `fastembed` provider；其他 provider 抛 `ValueError`。
    """
    if retrieval_settings.embedding_provider == "openai_compatible":
        from backend.video_summary.infrastructure.rag.agent_memory.api_models import ApiEmbedding, ModelApiSettings
        return ApiEmbedding(ModelApiSettings(retrieval_settings.embedding_endpoint,
            retrieval_settings.embedding_model, retrieval_settings.embedding_api_key,
            retrieval_settings.api_timeout_seconds, retrieval_settings.embedding_dimensions),
            batch_size=retrieval_settings.embedding_batch_size, client=model_http_client)
    if retrieval_settings.embedding_provider == "fastembed":
        return build_fastembed_embedding(
            model_name=retrieval_settings.embedding_model,
            device=retrieval_settings.embedding_device,
            embed_batch_size=retrieval_settings.embedding_batch_size,
            cache_dir=str(cache_dir) if cache_dir is not None else None,
            model_path=str(model_path) if model_path is not None else None,
        )
    raise ValueError(
        f"Unsupported embedding provider: {retrieval_settings.embedding_provider}"
    )


def _build_filters(
    *,
    scope_type: str,
    series_id: str,
    video_id: str,
    target_source: str,
    source_tags: list[str],
) -> MetadataFilters:
    """根据 scope/来源组装 LlamaIndex MetadataFilters。

    规则：
        - 始终按 series_id 过滤；
        - `scope_type == "video"` 时再追加 video_id 过滤；
        - 根据 `source_tags` / `target_source` 推导 source_family 过滤，
          多家族时使用 OR 组合。
    """
    filters: list[MetadataFilter | MetadataFilters] = [
        MetadataFilter(key="series_id", value=series_id),
    ]
    if scope_type == "video":
        filters.append(MetadataFilter(key="video_id", value=video_id))
    family_filters = _build_source_family_filters(source_tags, target_source=target_source)
    if family_filters:
        if len(family_filters) == 1:
            filters.append(family_filters[0])
        else:
            filters.append(MetadataFilters(filters=family_filters, condition=FilterCondition.OR))
    return MetadataFilters(filters=filters, condition=FilterCondition.AND)


def _build_source_family_filters(
    source_tags: list[str],
    *,
    target_source: str,
) -> list[MetadataFilter]:
    """把 `source_tags` 翻译为 source_family 级别的 MetadataFilter 列表。

    优先级：`source_tags` 非空时按显式标签映射；否则回退到 `target_source`；
    最终多个家族用 `FilterOperator.IN` 合成单个过滤项。
    """
    if source_tags:
        families = []
        for tag in source_tags:
            if tag == "summary":
                families.append("summary")
            elif tag == "transcript":
                families.append("transcript")
            elif tag == "notes":
                families.append("notes")
            elif tag == "cards":
                families.append("cards")
            elif tag == "visual":
                families.append("visual")
        if families:
            unique_families = list(dict.fromkeys(families))
            if len(unique_families) == 1:
                return [MetadataFilter(key="source_family", value=unique_families[0])]
            return [
                MetadataFilter(
                    key="source_family",
                    value=unique_families,
                    operator=FilterOperator.IN,
                )
            ]
    if target_source == "summary":
        return [MetadataFilter(key="source_family", value="summary")]
    if target_source == "transcript":
        return [MetadataFilter(key="source_family", value="transcript")]
    if target_source == "visual":
        return [MetadataFilter(key="source_family", value="visual")]
    return []


def _build_series_signatures(workspace: VideoLibraryReader) -> SeriesSignatureMap:
    """为工作区每个系列生成一份"内容指纹签名"，作为索引一致性的判据。"""
    signatures: SeriesSignatureMap = {}
    for series in workspace.list_series():
        signatures[series.id] = _build_series_signature(workspace, series.id)
    return signatures


def _build_series_signature(workspace: VideoLibraryReader, series_id: str) -> SeriesSignature:
    """为一个系列生成签名：把每条视频的状态与可检索制品哈希拼成有序元组。

    系列不存在时返回空元组，便于"系列已被删除"这种边界情况。
    """
    series = next((item for item in workspace.list_series() if item.id == series_id), None)
    if series is None:
        return ()
    return tuple(sorted(_build_video_signature(workspace, series, video) for video in series.videos))


def _build_video_signature(workspace: VideoLibraryReader, series, video) -> str:
    artifacts = (
        workspace.get_video_summary(series.id, video.id),
        workspace.get_video_transcript(series.id, video.id),
        workspace.get_video_notes(series.id, video.id),
        workspace.get_video_knowledge_cards(series.id, video.id),
        _get_visual_evidence(workspace, series.id, video.id),
        _get_ai_summary(workspace, series.id, video.id),
        _get_ai_summary_visual_evidence(workspace, series.id, video.id),
        (series.title, video.title),
    )
    return f"{series.id}:{video.id}:{video.status}:{int(video.processed)}:" + ":".join(
        _artifact_fingerprint(value) for value in artifacts
    )


def _build_workspace_signature(workspace: VideoLibraryReader) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """生成旧版全工作区签名（`(series_ids, video_parts)`），用于兼容历史 signature 文件。"""
    signatures = _build_series_signatures(workspace)
    return tuple(sorted(signatures)), tuple(sorted(item for signature in signatures.values() for item in signature))


def _artifact_fingerprint(value: object) -> str:
    """把任意 Pydantic / dict 对象序列化为 SHA1，作为内容指纹。

    `None` 返回字面量 `"0"`（与缺失制品区分）；其他值用 `model_dump(mode="json")`
    序列化后排序编码，保证字段顺序无关。
    """
    if value is None:
        return "0"
    if hasattr(value, "model_dump"):
        payload = value.model_dump(mode="json")
    else:
        payload = value
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha1(encoded).hexdigest()


def _build_documents(workspace: VideoLibraryReader) -> list[RetrievalDocument]:
    """遍历工作区所有系列，把每条视频的制品汇总成待索引文档列表（用于全量重建）。"""
    documents: list[RetrievalDocument] = []
    for series in workspace.list_series():
        documents.extend(_build_documents_for_series(workspace, series_id=series.id))
    return documents


def _build_documents_for_series(
    workspace: VideoLibraryReader,
    *,
    series_id: str,
) -> list[RetrievalDocument]:
    """为单个系列下的所有视频构建检索文档；系列不存在时返回空列表。"""
    series = next((item for item in workspace.list_series() if item.id == series_id), None)
    if series is None:
        return []
    documents: list[RetrievalDocument] = []
    for video in series.videos:
        documents.extend(_build_documents_for_video(workspace, series_id=series.id, video_id=video.id))
    return documents


def _build_documents_for_video(
    workspace: VideoLibraryReader,
    *,
    series_id: str,
    video_id: str,
) -> list[RetrievalDocument]:
    """为单个视频读取四类制品并交给 `_build_documents_for_assets` 合成文档。"""
    return _build_documents_for_assets(
        summary=workspace.get_video_summary(series_id, video_id),
        ai_summary=_get_ai_summary(workspace, series_id, video_id),
        transcript=workspace.get_video_transcript(series_id, video_id),
        notes=workspace.get_video_notes(series_id, video_id),
        knowledge_cards=workspace.get_video_knowledge_cards(series_id, video_id),
        visual_evidence=_get_visual_evidence(workspace, series_id, video_id),
        ai_summary_visual_evidence=_get_ai_summary_visual_evidence(workspace, series_id, video_id),
    )


def _build_documents_for_assets(
    *,
    summary,
    ai_summary,
    transcript,
    notes,
    knowledge_cards,
    visual_evidence,
    ai_summary_visual_evidence,
) -> list[RetrievalDocument]:
    """把四类制品（总结/转写/笔记/知识卡）按"存在则加入"的原则拼成文档列表。"""
    documents: list[RetrievalDocument] = []
    if summary is not None:
        documents.extend(_build_summary_documents(summary))
    if ai_summary is not None:
        documents.extend(_build_ai_summary_documents(ai_summary))
    if transcript is not None:
        documents.extend(_build_transcript_documents(transcript))
    if notes is not None:
        documents.extend(_build_notes_documents(notes))
    if knowledge_cards is not None:
        documents.extend(_build_knowledge_card_documents(knowledge_cards))
    if visual_evidence is not None:
        documents.extend(_build_visual_evidence_documents(visual_evidence))
    if ai_summary_visual_evidence is not None:
        documents.extend(_build_ai_summary_visual_evidence_documents(ai_summary_visual_evidence))
    return documents


def build_embedding_profile(settings: AgentRetrievalSettings) -> dict[str, object]:
    """Identity of the stored vectors; a published index whose profile differs gets rebuilt."""
    return {"provider": settings.embedding_provider, "model": settings.embedding_model,
        "endpoint": settings.embedding_endpoint, "dimensions": settings.embedding_dimensions,
        "text_format": EMBEDDING_TEXT_FORMAT}


def _excluded_embed_metadata_keys(metadata: dict[str, object]) -> list[str]:
    return [key for key, value in metadata.items() if key not in EMBED_METADATA_KEYS or value in ("", None)]


def _to_llama_documents(documents: list[RetrievalDocument]) -> list[Document]:
    """把内部 `RetrievalDocument` 转换为 LlamaIndex `Document`，并把 `doc_id` 作为主键。

    metadata 全量保存（过滤与引用要用），但只有 `EMBED_METADATA_KEYS` 中的非空字段进入 embedding 文本。
    LLM 模式的 metadata 文本没有任何地方使用，全部排除：切分器按 EMBED/LLM 两者中较长的一份扣减
    chunk 预算，不排除时整份 metadata 超过 chunk size 会让索引刷新直接报错。
    """
    return [
        Document(
            id_=str(document.metadata["doc_id"]),
            text=document.text,
            metadata=document.metadata,
            excluded_embed_metadata_keys=_excluded_embed_metadata_keys(document.metadata),
            excluded_llm_metadata_keys=list(document.metadata),
        )
        for document in documents
    ]


def _build_summary_documents(summary) -> list[RetrievalDocument]:
    """把视频总结拆成"全局总览 + 每章一条"的检索文档。

    全局文档包含一句话总结/核心问题/关键要点；每个章节单独成一条，便于按
    章节做精细化检索。
    """
    payload = summary.summary
    docs: list[RetrievalDocument] = []
    summary_text = "\n".join(
        part
        for part in [
            str(payload.get("one_sentence_summary", "")).strip(),
            str(payload.get("core_problem", "")).strip(),
            "\n".join(
                item.strip()
                for item in payload.get("key_takeaways", [])
                if isinstance(item, str) and item.strip()
            ),
        ]
        if part
    )
    if summary_text:
        docs.append(
            RetrievalDocument(
                text=summary_text,
                metadata=_with_common_metadata(
                    {
                    "doc_id": f"series:{summary.series_id}:video:{summary.video_id}:summary_global",
                    "series_id": summary.series_id,
                    "video_id": summary.video_id,
                    "title": summary.title,
                    "source_type": "summary_global",
                    "source_family": "summary",
                    }
                ),
            )
        )
    for chapter in payload.get("chapters", []):
        if not isinstance(chapter, dict):
            continue
        chapter_text = "\n".join(
            part
            for part in [
                str(chapter.get("title", "")).strip(),
                str(chapter.get("summary", "")).strip(),
                "\n".join(
                    item.strip()
                    for item in chapter.get("key_points", [])
                    if isinstance(item, str) and item.strip()
                ),
            ]
            if part
        )
        if not chapter_text:
            continue
        docs.append(
            RetrievalDocument(
                text=chapter_text,
                metadata=_with_common_metadata(
                    {
                    "doc_id": f"series:{summary.series_id}:video:{summary.video_id}:summary_chapter:{str(chapter.get('id', '')).strip() or str(chapter.get('title', '')).strip()}",
                    "series_id": summary.series_id,
                    "video_id": summary.video_id,
                    "title": summary.title,
                    "source_type": "summary_chapter",
                    "source_family": "summary",
                    "chapter_title": str(chapter.get("title", "")).strip(),
                    "start_seconds": chapter.get("start_seconds"),
                    "end_seconds": chapter.get("end_seconds"),
                    }
                ),
            )
        )
    return docs


def _build_ai_summary_documents(ai_summary) -> list[RetrievalDocument]:
    """把唯一 AI 概括作为独立 RAG 来源，不混入时间轴 summary。"""
    text = "\n".join(part for part in [str(ai_summary.title).strip(), str(ai_summary.content).strip()] if part)
    if not text:
        return []
    return [
        RetrievalDocument(
            text=text,
            metadata=_with_common_metadata(
                {
                    "doc_id": f"series:{ai_summary.series_id}:video:{ai_summary.video_id}:ai_summary",
                    "series_id": ai_summary.series_id,
                    "video_id": ai_summary.video_id,
                    "title": ai_summary.title,
                    "source_type": "ai_summary",
                    "source_family": "ai_summary",
                }
            ),
        )
    ]


def _build_visual_evidence_documents(visual_evidence) -> list[RetrievalDocument]:
    """将每张截图的文字解释作为独立的可定位 RAG 证据。"""
    documents: list[RetrievalDocument] = []
    for frame in visual_evidence.frames:
        text = str(frame.text).strip()
        if not text:
            continue
        documents.append(
            RetrievalDocument(
                text=text,
                metadata=_with_common_metadata(
                    {
                        "doc_id": (
                            f"series:{visual_evidence.series_id}:video:{visual_evidence.video_id}:"
                            f"visual_frame:{frame.image_filename}"
                        ),
                        "series_id": visual_evidence.series_id,
                        "video_id": visual_evidence.video_id,
                        "source_type": "visual_frame",
                        "source_family": "visual",
                        "chapter_id": frame.chapter_id,
                        "start_seconds": frame.timestamp_seconds,
                        "end_seconds": frame.timestamp_seconds,
                        "image_filename": frame.image_filename,
                    }
                ),
            )
        )
    return documents


def _build_ai_summary_visual_evidence_documents(visual_evidence) -> list[RetrievalDocument]:
    """把 AI 概括帧池证据作为可定位的独立视觉来源。"""
    documents: list[RetrievalDocument] = []
    for frame in visual_evidence.frames:
        if not str(frame.text).strip():
            continue
        documents.append(
            RetrievalDocument(
                text=frame.text.strip(),
                metadata=_with_common_metadata(
                    {
                        "doc_id": f"series:{visual_evidence.series_id}:video:{visual_evidence.video_id}:ai_summary_visual:{frame.timestamp_seconds}",
                        "series_id": visual_evidence.series_id,
                        "video_id": visual_evidence.video_id,
                        "source_type": "visual_frame",
                        "source_family": "visual",
                        "start_seconds": frame.timestamp_seconds,
                        "end_seconds": frame.timestamp_seconds,
                    }
                ),
            )
        )
    return documents


def _get_visual_evidence(workspace: VideoLibraryReader, series_id: str, video_id: str):
    """兼容尚未实现新视觉制品读取端口的历史测试/外部工作区。"""
    reader = getattr(workspace, "get_video_visual_evidence", None)
    return reader(series_id, video_id) if callable(reader) else None


def _get_ai_summary(workspace: VideoLibraryReader, series_id: str, video_id: str):
    reader = getattr(workspace, "get_video_ai_summary", None)
    return reader(series_id, video_id) if callable(reader) else None


def _get_ai_summary_visual_evidence(workspace: VideoLibraryReader, series_id: str, video_id: str):
    reader = getattr(workspace, "get_video_ai_summary_visual_evidence", None)
    return reader(series_id, video_id) if callable(reader) else None


_TRANSCRIPT_CHUNK_TARGET_CHARS = 260
_TRANSCRIPT_CHUNK_MAX_SECONDS = 45.0
_TRANSCRIPT_CHUNK_MAX_GAP_SECONDS = 5.0


def _build_transcript_documents(transcript) -> list[RetrievalDocument]:
    """把连续短字幕按语义长度与时间窗合并为 `transcript_chunk` 文档，保留首尾起止时间。

    B 站自带字幕通常每 2~3 秒一条（每条仅 8~15 字），逐条裸切会让 1 小时视频产出
    1500~2500 条极碎文档、触发数百次串行 Embedding 请求且语义残缺。合并为
    约 260 字 / 45 秒窗口（遇 5 秒以上停顿断开）可减少约 10 倍向量数并提升召回质量。
    """
    docs: list[RetrievalDocument] = []
    chunk_texts: list[str] = []
    chunk_chars = 0
    chunk_start: float | None = None
    chunk_end: float | None = None

    def flush() -> None:
        nonlocal chunk_texts, chunk_chars, chunk_start, chunk_end
        if not chunk_texts or chunk_start is None or chunk_end is None:
            chunk_texts, chunk_chars, chunk_start, chunk_end = [], 0, None, None
            return
        docs.append(
            RetrievalDocument(
                text=" ".join(chunk_texts),
                metadata=_with_common_metadata(
                    {
                        "doc_id": f"series:{transcript.series_id}:video:{transcript.video_id}:transcript:{chunk_start}-{chunk_end}",
                        "series_id": transcript.series_id,
                        "video_id": transcript.video_id,
                        "title": transcript.title,
                        "source_type": "transcript_chunk",
                        "source_family": "transcript",
                        "start_seconds": chunk_start,
                        "end_seconds": chunk_end,
                    }
                ),
            )
        )
        chunk_texts, chunk_chars, chunk_start, chunk_end = [], 0, None, None

    for segment in transcript.segments:
        text = str(segment.text).strip()
        if not text:
            continue
        start = float(segment.start_seconds)
        end = float(segment.end_seconds)
        if chunk_texts and chunk_start is not None and chunk_end is not None:
            gap = start - chunk_end
            span = end - chunk_start
            projected_chars = chunk_chars + 1 + len(text)
            if (
                gap > _TRANSCRIPT_CHUNK_MAX_GAP_SECONDS
                or span > _TRANSCRIPT_CHUNK_MAX_SECONDS
                or projected_chars > _TRANSCRIPT_CHUNK_TARGET_CHARS
            ):
                flush()
        if chunk_start is None:
            chunk_start = start
        chunk_end = end
        chunk_texts.append(text)
        chunk_chars = chunk_chars + len(text) + (1 if len(chunk_texts) > 1 else 0)

    flush()
    return docs


def _build_notes_documents(notes) -> list[RetrievalDocument]:
    """把每条笔记转成 `note` 文档，metadata 含 `note_id` 与 `note_source`。

    空标题或空内容的笔记会被跳过。
    """
    docs: list[RetrievalDocument] = []
    for note in notes.notes:
        note_text = "\n".join(
            part
            for part in [
                str(note.title).strip(),
                readable_note_content(str(note.content).strip()),
            ]
            if part
        ).strip()
        if not note_text:
            continue
        docs.append(
            RetrievalDocument(
                text=note_text,
                metadata=_with_common_metadata(
                    {
                    "doc_id": f"series:{notes.series_id}:video:{notes.video_id}:note:{note.id}",
                    "series_id": notes.series_id,
                    "video_id": notes.video_id,
                    "title": notes.title,
                    "source_type": "note",
                    "source_family": "notes",
                    "note_id": note.id,
                    "note_source": note.source,
                    }
                ),
            )
        )
    return docs


def _build_knowledge_card_documents(cards) -> list[RetrievalDocument]:
    """把每张知识卡转成 `knowledge_card` 文档，metadata 含 `card_id` 与 `card_kind`。

    文本拼接顺序为 title → summary → details → keywords；空文本会被跳过。
    """
    docs: list[RetrievalDocument] = []
    for card in cards.cards:
        card_text = "\n".join(
            part
            for part in [
                str(card.title).strip(),
                str(card.summary).strip(),
                str(card.details).strip(),
                " ".join(keyword.strip() for keyword in card.keywords if isinstance(keyword, str) and keyword.strip()),
            ]
            if part
        ).strip()
        if not card_text:
            continue
        docs.append(
            RetrievalDocument(
                text=card_text,
                metadata=_with_common_metadata(
                    {
                    "doc_id": f"series:{cards.series_id}:video:{cards.video_id}:knowledge_card:{card.id}",
                    "series_id": cards.series_id,
                    "video_id": cards.video_id,
                    "title": cards.title,
                    "source_type": "knowledge_card",
                    "source_family": "cards",
                    "card_id": card.id,
                    "card_kind": card.kind,
                    }
                ),
            )
        )
    return docs


def _with_common_metadata(metadata: dict[str, object]) -> dict[str, object]:
    """为 metadata 补齐 `COMMON_METADATA_DEFAULTS` 中的缺省键，并把 `None` 归一为空字符串。"""
    merged = dict(COMMON_METADATA_DEFAULTS)
    merged.update(metadata)
    for key in ("chapter_title", "note_id", "note_source", "card_id", "card_kind"):
        if merged.get(key) is None:
            merged[key] = ""
    return merged


def _reset_lancedb_table(db_uri: str, table_name: str) -> None:
    """删除指定 LanceDB 表；不存在时静默忽略（用于调试或重建前清空）。"""
    connection = lancedb.connect(db_uri)
    try:
        connection.drop_table(table_name)
    except Exception:
        # table 不存在时直接忽略，后续会重建
        pass


def _video_rows_where(series_id: str, video_id: str) -> str:
    return (f"metadata.series_id = '{_escape_lance_string(series_id)}' "
        f"and metadata.video_id = '{_escape_lance_string(video_id)}'")


def _series_rows_where(series_id: str) -> str:
    return f"metadata.series_id = '{_escape_lance_string(series_id)}'"


def _delete_rows(*, db_uri: str, table_name: str, where: str) -> None:
    """按 SQL 风格的 `where` 条件从 LanceDB 表中删除若干行（无则抛异常）。"""
    connection = lancedb.connect(db_uri)
    table = connection.open_table(table_name)
    table.delete(where)


def _optimize_lancedb_table(db_uri: str, table_name: str) -> None:
    """对 LanceDB 表执行合并清理，删除 10 分钟以上的旧版本（清理时机不可控）。"""
    connection = lancedb.connect(db_uri)
    table = connection.open_table(table_name)
    table.optimize(cleanup_older_than=LANCEDB_OPTIMIZE_CLEANUP_OLDER_THAN)


def _table_exists(db_uri: str, table_name: str) -> bool:
    """Check table presence; storage errors must propagate."""
    connection = lancedb.connect(db_uri)
    table_names = set(connection.table_names())
    return table_name in table_names


def _escape_lance_string(value: str) -> str:
    """把字符串中的 `\\` 与 `'` 转义，供 SQL `where` 子串拼接使用。"""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _write_signature_file(
    db_uri: str,
    table_name: str,
    signature: SeriesSignatureMap,
) -> None:
    """Cache indexed content fingerprints; durable revisions remain in SQL."""
    path = Path(db_uri) / "index-content.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"table": table_name, "series": signature}, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def _read_signature_file(
    db_uri: str,
    table_name: str,
) -> SeriesSignatureMap | None:
    """Read fingerprints belonging to this immutable index generation."""
    path = Path(db_uri) / "index-content.json"
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload["table"] != table_name:
        raise ValueError("RAG content cache does not match the index table.")
    return {key: tuple(values) for key, values in payload["series"].items()}


def _expand_transcript_hit(
    *,
    workspace: VideoLibraryReader,
    series_id: str,
    video_id: str,
    hit: dict[str, object],
    context_window_seconds: int,
) -> dict[str, object]:
    """对转写命中按 `context_window_seconds` 前后扩展，输出更完整的文本片段。

    若命中缺少起止时间或转写读取失败，则原样返回 `hit`；
    若窗口内没有任何分片，也保持原 hit 不变。
    """
    transcript = workspace.get_video_transcript(series_id, video_id)
    if transcript is None:
        return hit
    start = float(hit.get("start_seconds") or 0.0) - context_window_seconds
    end = float(hit.get("end_seconds") or 0.0) + context_window_seconds
    segments = [
        segment
        for segment in transcript.segments
        if not (segment.end_seconds < start or segment.start_seconds > end)
    ]
    if not segments:
        return hit
    segment_items = [
        {
            "start_seconds": segment.start_seconds,
            "end_seconds": segment.end_seconds,
            "text": segment.text,
        }
        for segment in segments
        if str(segment.text).strip()
    ]
    return {
        **hit,
        "best_match": {
            "start_seconds": hit.get("start_seconds"),
            "end_seconds": hit.get("end_seconds"),
            "text": hit.get("text") or hit.get("snippet"),
        },
        "start_seconds": segments[0].start_seconds,
        "end_seconds": segments[-1].end_seconds,
        "text": " ".join(segment.text for segment in segments),
        "snippet": " ".join(segment.text for segment in segments),
        "segments": segment_items,
    }


def _serialize_tool_state(tool) -> dict[str, object]:
    """把工具栏的 `ToolState` 序列化为简化的状态字典，供 LLM/前端消费。"""
    return {
        "id": tool.id,
        "title": tool.title,
        "available": tool.available,
        "generated": tool.generated,
        "status": tool.status,
    }
