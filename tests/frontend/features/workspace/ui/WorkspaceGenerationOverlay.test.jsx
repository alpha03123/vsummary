import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { WorkspaceGenerationOverlay } from "@workspace/workspace/ui/WorkspaceGenerationOverlay";

it("keeps an embedded task reachable without a sidebar and cancels only on explicit action", () => {
  const onCancel = vi.fn();
  render(<WorkspaceGenerationOverlay generationProgress={42}
    generationSnapshot={{ status: "running", stage: "transcribe" }} onCancel={onCancel} />);
  const open = () => fireEvent.click(screen.getByRole("button", {name: /展开进度/}));
  open();
  fireEvent.click(screen.getByRole("button", {name:"收起进度"}));
  expect(onCancel).not.toHaveBeenCalled();
  open();
  fireEvent.click(screen.getByRole("button", {name:"取消"}));
  expect(onCancel).toHaveBeenCalledOnce();
});
