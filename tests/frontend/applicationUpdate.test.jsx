import { StrictMode } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "@src/App";

const pack = { installation_kind: "pack", current_version: "v0.6.4", variant: "cpu" };
const delta = { ...pack, update_available: true, latest_version: "v0.6.5", can_apply: true };

function launch(check, schedule) {
  vi.stubGlobal("fetch", vi.fn(async (path, init) => {
    if (path === "/api/application-update") return Response.json(await check());
    if (path === "/api/application-update/apply") return Response.json(await schedule(init.method));
    if (path === "/api/provider-settings") return Response.json({ llm_provider: "openai", openai_model: "demo", openai_base_url: "" });
    if (path === "/api/videos") return Response.json({ workspace: { id: "demo", title: "VSummary" }, series: [] });
    if (path === "/api/legacy-migration/latest") return Response.json(null);
    if (path.startsWith("/api/asr/") || path === "/api/rag/models") return Response.json([]);
    return Response.json({});
  }));
  return render(<StrictMode><App /></StrictMode>);
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

it("checks once at startup and opens the delta action directly without rechecking", async () => {
  const check = vi.fn().mockResolvedValue({ ...delta, releases_url: "https://github.com/example/demo/releases" });
  launch(check);
  fireEvent.click(await screen.findByRole("button", { name: /可更新至 v0.6.5/ }));
  expect(await screen.findByRole("button", { name: "立即更新" })).toBeEnabled();
  expect(screen.getByRole("link", { name: "查看发布页" })).toHaveAttribute("href", "https://github.com/example/demo/releases");
  expect(check).toHaveBeenCalledTimes(1);
});

it("waits for confirmation and a prepared update before showing the restart countdown", async () => {
  const ready = Promise.withResolvers();
  const schedule = vi.fn(() => ready.promise);
  launch(async () => delta, schedule);
  fireEvent.click(await screen.findByRole("button", { name: "查看更新" }));
  fireEvent.click(await screen.findByRole("button", { name: "立即更新" }));
  expect(schedule).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "确认更新" }));
  expect(await screen.findByRole("button", { name: "正在准备" })).toBeDisabled();
  expect(schedule).toHaveBeenCalledWith("POST");
  ready.resolve({ target_version: delta.latest_version, restart_after_seconds: 3 });
  expect(await screen.findByRole("button", { name: /秒后重启/ })).toBeDisabled();
  expect(schedule).toHaveBeenCalledTimes(1);
});

it("offers the full package directly when there is no usable delta", async () => {
  const url = "https://example.test/full-gpu.7z";
  launch(async () => ({
    ...delta, variant: "gpu", current_version: "v0.6.0", can_apply: false,
    requires_full_package: true, full_package_url: url,
  }));
  const notice = await screen.findByRole("complementary", { name: "版本更新提示" });
  expect(notice).toHaveTextContent("完整安装包");
  expect(notice).not.toHaveTextContent("自动更新");
  fireEvent.click(within(notice).getByRole("button", { name: "查看更新" }));
  expect(await screen.findByRole("link", { name: "下载完整包" })).toHaveAttribute("href", url);
  expect(screen.queryByRole("button", { name: "立即更新" })).toBeNull();
  expect(screen.queryByText(/自动重启/)).toBeNull();
});

it("dismisses without stealing focus and remembers each version across host restarts", async () => {
  const first = launch(async () => delta);
  const notice = await screen.findByRole("complementary", { name: "版本更新提示" });
  expect(notice.contains(document.activeElement)).toBe(false);
  fireEvent.keyDown(window, { key: "Escape" });
  expect(notice).not.toBeInTheDocument();
  first.unmount();
  const second = launch(async () => delta);
  await screen.findByRole("button", { name: /可更新至/ });
  expect(screen.queryByRole("button", { name: "查看更新" })).toBeNull();
  second.unmount();
  launch(async () => ({ ...delta, latest_version: "v0.6.6" }));
  fireEvent.click(await screen.findByRole("button", { name: "关闭更新提示" }));
  expect(screen.queryByRole("button", { name: "查看更新" })).toBeNull();
});

it("expands only the latest release and renders untrusted notes without HTML, images or unsafe links", async () => {
  launch(async () => ({ ...delta, current_version: "v0.6.3", release_notes: [
    { version: "v0.6.5", body: "## v0.6.5\n# Feature\n[docs](https://example.test) [bad](javascript:alert) [local](/admin) ![pixel](https://example.test/image)\n\n<img src=x />" },
    { version: "v0.6.4", body: "### Feature\n- older" },
  ] }));
  fireEvent.click(await screen.findByRole("button", { name: "查看更新" }));
  const notes = await screen.findByRole("region", { name: "更新内容" });
  const details = notes.querySelectorAll("details");
  expect(details[0].open).toBe(true);
  expect(details[1].open).toBe(false);
  expect(notes.querySelectorAll("a")).toHaveLength(1);
  expect(notes.querySelector("a").protocol).toBe("https:");
  expect(notes.querySelector("img")).toBeNull();
  expect(notes.querySelectorAll("h5")).toHaveLength(2);
});

it("keeps the installed version on failure and shares retry results with the toolbar", async () => {
  const check = vi.fn()
    .mockResolvedValueOnce({ ...pack, check_failed: true, message: "无法获取更新清单" })
    .mockResolvedValueOnce(delta)
    .mockRejectedValueOnce(new Error("offline"));
  launch(check);
  await screen.findByText(pack.current_version);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: /可更新至/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "设置" }));
  fireEvent.click(await screen.findByRole("button", { name: "应用更新" }));
  await waitFor(() => expect(screen.getByText("无法获取更新清单")).toBeVisible());
  const panel = within(screen.getByRole("region", { name: "应用更新" }));
  expect(panel.getByText(pack.current_version)).toBeInTheDocument();
  expect(panel.getByText("cpu")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重新检查" }));
  expect(await screen.findByRole("button", { name: /可更新至/ })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "检查更新" }));
  await screen.findByRole("button", { name: "重新检查" });
  expect(panel.getByText(pack.current_version)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /可更新至/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "立即更新" })).toBeNull();
  expect(check).toHaveBeenCalledTimes(3);
});

it("does not offer an update or a manual remote check on source installations", async () => {
  const check = vi.fn().mockResolvedValue({
    installation_kind: "source", current_version: "v0.6.5",
    release_notes: ["未发布", "v0.6.5", "v0.6.4"].map((version) => ({ version, body: "- 内容" })),
  });
  launch(check);
  await waitFor(() => expect(check).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("button", { name: /可更新至/ })).toBeNull();
  const badge = await screen.findByRole("button", { name: "v0.6.5" });
  expect(badge.title).toContain("源码版");
  fireEvent.click(badge);
  const notes = await screen.findByRole("region", { name: "更新内容" });
  expect([...notes.querySelectorAll("details")].map((entry) => entry.open)).toEqual([false, true, false]);
  expect(screen.queryByRole("button", { name: "立即更新" })).toBeNull();
  expect(screen.queryByRole("button", { name: "检查更新" })).toBeNull();
  expect(check).toHaveBeenCalledTimes(1);
});
