import { createPortal } from "react-dom";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { BrainCircuit, CalendarDays, Check, ChevronDown, ChevronRight, FileText, GripVertical, LayoutGrid, ListChecks, Lock, MessageSquare, Network, PanelBottom, PanelRight, PlaySquare, Plus, Presentation, StickyNote, X } from "lucide-react";
import { Mosaic, MosaicWindow } from "react-mosaic-component";

import { useOutsidePointerUp } from "../../shared/lib/useOutsidePointerUp";
import { WorkspaceStateBlock } from "./shared/WorkspaceStateBlock";
import { getPanelType, getStudioPanelIds } from "./workspaceLayout";

const PANEL_META = {
  studio: { label: "全部工具", icon: LayoutGrid },
  preview: { label: "视频预览", icon: PlaySquare },
  overview: { label: "逐字稿", icon: FileText },
  "ai-summary": { label: "AI 概括", icon: ListChecks },
  mindmap: { label: "思维导图", icon: Network },
  "knowledge-cards": { label: "知识卡片", icon: BrainCircuit },
  "study-plan": { label: "学习计划", icon: CalendarDays },
  courseware: { label: "视频课件", icon: Presentation },
  notes: { label: "我的笔记", icon: StickyNote },
  "ai-chat": { label: "AI 对话", icon: MessageSquare },
  "series-overview": { label: "全局 AI 概括", icon: FileText },
  "series-mindmap": { label: "全局思维导图", icon: Network },
  "series-notes": { label: "全局笔记", icon: StickyNote },
  "series-study-plan": { label: "课程学习计划", icon: CalendarDays },
};

function PanelToolSwitcher({
  panelId,
  currentType,
  meta,
  toolOptions,
  onFocus,
  onSelectTool,
  narrow = false,
  active = false,
}) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState(null);
  const triggerRef = useRef(null);
  const menuRef = useRef(null);
  const Icon = meta.icon;

  useLayoutEffect(() => {
    if (!open) {
      return undefined;
    }
    const updatePosition = () => {
      const bounds = triggerRef.current?.getBoundingClientRect();
      if (!bounds) {
        return;
      }
      const menuWidth = menuRef.current?.getBoundingClientRect().width || 236;
      const left = Math.max(12, Math.min(bounds.left, window.innerWidth - menuWidth - 12));
      setPosition({ left, top: bounds.bottom + 6 });
    };
    updatePosition();
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", updatePosition, true);
    return () => {
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", updatePosition, true);
    };
  }, [open]);

  useOutsidePointerUp(open, [triggerRef, menuRef], () => setOpen(false));

  useEffect(() => {
    if (!open) {
      return undefined;
    }
    const handleKeyDown = (event) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open]);

  const handleTriggerClick = () => {
    if (narrow && !active) {
      onFocus(panelId);
      return;
    }
    onFocus(panelId);
    setOpen((current) => !current);
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={handleTriggerClick}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-pressed={narrow ? active : undefined}
        title={narrow ? `${meta.label}（再次点击切换工具）` : `切换工具（当前：${meta.label}）`}
        className={narrow
          ? `inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl px-2.5 text-xs font-semibold transition-colors ${active ? "bg-accent/10 text-accent" : "text-subtle hover:bg-soft"}`
          : `inline-flex min-w-0 items-center gap-1.5 rounded-lg px-1.5 py-1 text-left transition-colors ${open ? "bg-soft text-strong" : "hover:bg-soft"} focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/35`}
      >
        <Icon size={narrow ? 15 : 16} className={narrow ? "shrink-0" : "shrink-0 text-subtle"} aria-hidden="true" />
        <span className={narrow ? "max-w-[9rem] truncate" : "truncate text-sm font-semibold text-strong"}>{meta.label}</span>
        {!narrow || active ? (
          <ChevronDown
            size={narrow ? 13 : 14}
            className={`shrink-0 transition-transform duration-150 ${open ? "rotate-180 text-accent" : narrow ? "opacity-75" : "text-faint"}`}
            aria-hidden="true"
          />
        ) : null}
      </button>
      {open && typeof document !== "undefined" ? createPortal(
        <div
          ref={menuRef}
          role="menu"
          aria-label="切换面板工具"
          onPointerDown={(event) => event.stopPropagation()}
          style={position ? { left: position.left, top: position.top } : { left: -9999, top: -9999 }}
          className="workspace-elevated-panel fixed z-[75] max-h-[min(24rem,calc(100dvh-5rem))] min-w-[228px] overflow-y-auto rounded-2xl border p-1.5 shadow-xl motion-fade-scale"
        >
          {toolOptions.map((option) => {
            const OptionIcon = option.meta.icon;
            const isCurrent = option.id === currentType;
            const disabled = Boolean(option.disabled);
            return (
              <button
                key={option.id}
                type="button"
                role="menuitemradio"
                aria-checked={isCurrent}
                disabled={disabled}
                onClick={() => {
                  setOpen(false);
                  if (!isCurrent) {
                    onSelectTool(panelId, option.id);
                  }
                }}
                className={`flex w-full items-center justify-between gap-2.5 rounded-xl px-2.5 py-2 text-left text-xs transition-colors ${
                  isCurrent
                    ? "bg-accent/10 font-bold text-accent"
                    : disabled
                      ? "cursor-not-allowed text-faint opacity-60"
                      : "font-medium text-body hover:bg-muted hover:text-strong"
                }`}
              >
                <span className="flex min-w-0 items-center gap-2">
                  <OptionIcon size={15} className={`shrink-0 ${isCurrent ? "text-accent" : disabled ? "text-faint" : "text-subtle"}`} aria-hidden="true" />
                  <span className="truncate">{option.meta.label}</span>
                  {option.meta.badge ? (
                    <span className="inline-flex shrink-0 items-center rounded-full border border-line bg-soft px-1.5 py-px text-[10px] font-semibold leading-none text-subtle">
                      {option.meta.badge}
                    </span>
                  ) : null}
                </span>
                <span className="flex shrink-0 items-center gap-1.5">
                  {isCurrent ? (
                    <Check size={14} className="text-accent" strokeWidth={2.5} aria-hidden="true" />
                  ) : disabled ? (
                    <>
                      {option.status?.label ? <span className="text-[11px] font-normal text-faint">{option.status.label}</span> : null}
                      <Lock size={12} className="text-faint" aria-hidden="true" />
                    </>
                  ) : option.status?.label ? (
                    <span className="text-[11px] font-normal text-faint">{option.status.label}</span>
                  ) : null}
                </span>
              </button>
            );
          })}
          <div className="my-1 border-t border-line-soft" />
          <button
            type="button"
            role="menuitemradio"
            aria-checked={currentType === "studio"}
            onClick={() => {
              setOpen(false);
              if (currentType !== "studio") {
                onSelectTool(panelId, "studio");
              }
            }}
            className={`flex w-full items-center justify-between gap-2.5 rounded-xl px-2.5 py-2 text-left text-xs transition-colors ${
              currentType === "studio"
                ? "bg-accent/10 font-bold text-accent"
                : "font-medium text-subtle hover:bg-muted hover:text-strong"
            }`}
          >
            <span className="flex min-w-0 items-center gap-2">
              <LayoutGrid size={15} className="shrink-0" aria-hidden="true" />
              <span>全部工具</span>
            </span>
            {currentType === "studio" ? <Check size={14} className="text-accent" strokeWidth={2.5} aria-hidden="true" /> : null}
          </button>
        </div>,
        document.body,
      ) : null}
    </>
  );
}

export function WorkspaceStudioPanels({ layout, panelTools, focusedPanel, onFocus, onClose, onSplit, onAddPanel, onLayoutChange, renderPanel, renderPanelActions, renderPanelLeadingActions, renderPanelTrailingActions, toolOptions = null, onSelectTool = null, narrow = false }) {
  const [mosaicLayout, setMosaicLayout] = useState(layout);
  const canSwitchTools = Boolean(toolOptions?.length && onSelectTool);

  useEffect(() => {
    setMosaicLayout(layout);
  }, [layout]);

  const addPanel = (
    <button type="button" onClick={onAddPanel} className="inline-flex items-center gap-2 rounded-lg bg-accent px-4 py-2.5 text-sm font-semibold text-on-accent transition-colors hover:bg-accent/90">
      <Plus size={16} aria-hidden="true" />
      添加一个面板
    </button>
  );
  const zeroState = (
    <WorkspaceStateBlock title="暂无打开的面板" description="添加一个面板以开始工作。" dashed>
      {addPanel}
    </WorkspaceStateBlock>
  );

  // Phones show one pane at a time. The saved layout is still the desktop one — tabs only change
  // which pane is visible, so a two-column arrangement made on a laptop never squeezes into 390px.
  if (narrow) {
    const panelIds = getStudioPanelIds(layout);
    if (!panelIds.length) {
      return <div className="flex h-full w-full min-w-0 bg-muted/40 p-1">{zeroState}</div>;
    }
    const activePanelId = panelIds.includes(focusedPanel) ? focusedPanel : panelIds[0];
    const activeType = panelTools[activePanelId] ?? getPanelType(activePanelId);
    const meta = PANEL_META[activeType] ?? PANEL_META.studio;
    return (
      <div className="flex h-full w-full min-w-0 flex-col bg-muted/40">
        <header className="flex shrink-0 items-center gap-1 border-b border-line/80 px-1.5 py-1.5">
          <div className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto">
            {panelIds.map((panelId) => {
              const type = panelTools[panelId] ?? getPanelType(panelId);
              const panelMeta = PANEL_META[type] ?? PANEL_META.studio;
              const PanelIcon = panelMeta.icon;
              const active = panelId === activePanelId;
              if (canSwitchTools) {
                return (
                  <PanelToolSwitcher
                    key={panelId}
                    panelId={panelId}
                    currentType={type}
                    meta={panelMeta}
                    toolOptions={toolOptions}
                    onFocus={onFocus}
                    onSelectTool={onSelectTool}
                    narrow
                    active={active}
                  />
                );
              }
              return (
                <button key={panelId} type="button" onClick={() => onFocus(panelId)} aria-pressed={active} title={panelMeta.label}
                  className={`inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl px-2.5 text-xs font-semibold transition-colors ${active ? "bg-accent/10 text-accent" : "text-subtle hover:bg-soft"}`}>
                  <PanelIcon size={15} className="shrink-0" aria-hidden="true" />
                  <span className="max-w-[9rem] truncate">{panelMeta.label}</span>
                </button>
              );
            })}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {renderPanelLeadingActions?.(activePanelId, activeType)}
            {renderPanelActions?.(activePanelId, activeType)}
            {renderPanelTrailingActions?.(activePanelId, activeType)}
            {panelIds.length > 1 ? <button type="button" onClick={() => onClose(activePanelId)} className="workspace-mosaic-action text-faint hover:bg-danger-subtle hover:text-danger dark:hover:text-danger" title={`关闭${meta.label}`} aria-label={`关闭${meta.label}`}><X size={15} /></button> : null}
          </div>
        </header>
        <div className="min-h-0 flex-1 overflow-hidden">{renderPanel(activePanelId, activeType)}</div>
      </div>
    );
  }

  return (
    <div className="flex h-full w-full min-w-0">
      <Mosaic
        value={mosaicLayout}
        onChange={setMosaicLayout}
        onRelease={onLayoutChange}
        className="workspace-mosaic"
        resize={{ minimumPaneSizePercentage: 12 }}
        zeroStateView={zeroState}
        renderTile={(panelId, path) => {
          const type = panelTools[panelId] ?? getPanelType(panelId);
          const meta = PANEL_META[type] ?? PANEL_META.studio;
          const Icon = meta.icon;
          const panelActions = renderPanelActions?.(panelId, type);
          const panelLeadingActions = renderPanelLeadingActions?.(panelId, type);
          const panelTrailingActions = renderPanelTrailingActions?.(panelId, type);
          const isFocused = focusedPanel === panelId;

          return (
            <MosaicWindow
              path={path}
              title={meta.label}
              className={`workspace-mosaic-window ${isFocused ? "workspace-mosaic-window-focused" : ""}`}
              onDragStart={() => onFocus(panelId)}
              renderPreview={() => <div className="workspace-mosaic-drag-preview" aria-hidden="true" />}
              renderToolbar={() => (
                // w-full: the toolbar is a flex row, so without it the header (and its bottom rule)
                // stopped where the buttons ended.
                <header className="group/panel flex h-full w-full min-w-0 items-center justify-between border-b border-line-soft px-3 py-2">
                  <div className="flex min-w-0 items-center gap-1.5">
                    <GripVertical size={15} className="shrink-0 text-faint" aria-hidden="true" />
                    {/* Leading action = breadcrumb parent (全部工具), so it goes before the title: 全部工具 › AI 概括. */}
                    {panelLeadingActions ? (
                      <>
                        <div className="shrink-0 pl-1.5" onPointerDown={(event) => event.stopPropagation()}>{panelLeadingActions}</div>
                        <ChevronRight size={14} className="-ml-1 shrink-0 text-faint" aria-hidden="true" />
                      </>
                    ) : null}
                    {canSwitchTools ? (
                      <div className="min-w-0" onPointerDown={(event) => event.stopPropagation()}>
                        <PanelToolSwitcher
                          panelId={panelId}
                          currentType={type}
                          meta={meta}
                          toolOptions={toolOptions}
                          onFocus={onFocus}
                          onSelectTool={onSelectTool}
                        />
                      </div>
                    ) : (
                      <button type="button" onClick={() => onFocus(panelId)} className="inline-flex min-w-0 items-center gap-2 text-left">
                        <Icon size={16} className="shrink-0 text-subtle" /><span className="truncate text-sm font-semibold text-strong">{meta.label}</span>
                      </button>
                    )}
                  </div>
                  <div className="ml-auto flex min-w-0 flex-1 items-center" onPointerDown={(event) => event.stopPropagation()}>
                    <div className="ml-auto flex shrink-0 items-center gap-1">
                      {panelActions}
                      {/* Layout controls stay out of the way until the pointer or focus is on this
                          panel (or it is the focused one); touch screens, without hover, always show them. */}
                      <div className={`flex items-center gap-1 transition-opacity ${isFocused ? "" : "[@media(hover:hover)]:opacity-0"} group-hover/panel:opacity-100 group-focus-within/panel:opacity-100`}>
                      <button type="button" onClick={() => onSplit(panelId, "row")} className="workspace-mosaic-action workspace-mosaic-split" title="在右侧拆分面板" aria-label="在右侧拆分面板"><PanelRight size={15} /></button>
                      <button type="button" onClick={() => onSplit(panelId, "column")} className="workspace-mosaic-action workspace-mosaic-split" title="在下方拆分面板" aria-label="在下方拆分面板"><PanelBottom size={15} /></button>
                      <button type="button" onClick={() => onClose(panelId)} className="workspace-mosaic-action text-faint hover:bg-danger-subtle hover:text-danger dark:hover:text-danger" title={`关闭${meta.label}`} aria-label={`关闭${meta.label}`}><X size={15} /></button>
                      </div>
                    </div>
                    {panelTrailingActions ? <div className="ml-2 shrink-0">{panelTrailingActions}</div> : null}
                  </div>
                </header>
              )}
            >
              <div className="h-full min-h-0 overflow-hidden">{renderPanel(panelId, type)}</div>
            </MosaicWindow>
          );
        }}
      />
    </div>
  );
}
