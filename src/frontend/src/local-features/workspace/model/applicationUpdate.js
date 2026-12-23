import { useSyncExternalStore } from "react";
import { useWorkspaceRuntime } from "@alpha03123/vsummary-workspace-ui";

// One snapshot per local host, shared by the toolbar and the settings dialog.
export function createApplicationUpdateStore() {
  const listeners = new Set();
  let snapshot = { status: "idle", detail: "正在等待本地服务启动…", data: null };

  function publish(next) {
    snapshot = next;
    listeners.forEach((listener) => listener());
  }

  async function check(load) {
    if (snapshot.status === "checking") return;
    const { currentVersion, variant } = snapshot.data ?? {};
    const local = { currentVersion, variant };
    publish({ status: "checking", detail: "正在检查应用版本…", data: local });
    try {
      const data = await load();
      if (data.checkFailed) {
        publish({ status: "failed", detail: data.message, data });
      } else if (data.installationKind === "source") {
        publish({ status: "source", detail: data.message, data });
      } else if (data.updateAvailable) {
        const detail = data.requiresFullPackage
          ? "请将完整安装包解压到新目录，再在新版本中迁移旧版数据。"
          : "应用将下载更新并自动重启，保留你的数据和设置。";
        publish({ status: "available", detail, data });
      } else {
        publish({ status: "current", detail: "已是最新版本。", data });
      }
    } catch (error) {
      publish({ status: "failed", detail: `无法从本地服务检查更新，请重试。${error.message}`, data: local });
    }
  }

  async function apply(schedule) {
    const { data } = snapshot;
    publish({ status: "applying", detail: "正在下载并校验更新文件…", data });
    try {
      const { targetVersion, restartAfterSeconds } = await schedule();
      publish({
        status: "completed",
        detail: "更新文件已准备好，应用即将自动重启。",
        restartAt: Date.now() + restartAfterSeconds * 1000,
        data: { ...data, latestVersion: targetVersion },
      });
    } catch (error) {
      publish({ status: "failed", detail: error.message, data });
    }
  }

  return {
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getSnapshot: () => snapshot,
    start(load) {
      if (snapshot.status === "idle") void check(load);
    },
    check,
    apply,
  };
}

export function useApplicationUpdate() {
  const { host } = useWorkspaceRuntime();
  const store = host.applicationUpdate;
  const snapshot = useSyncExternalStore(store.subscribe, store.getSnapshot);
  return { snapshot, store };
}
