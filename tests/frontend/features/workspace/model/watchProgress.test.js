import { expect, it } from "vitest";
import { unionRanges, planWatch, coverage } from "@workspace/workspace/ui/watchProgress";

it("unions replays, excludes skipped portions and intersects multi-day chapters", () => {
  const ranges = unionRanges([[65, 90], [0, 30], [10, 35], [65, 70]]);
  expect(ranges).toEqual([[0, 35], [65, 90]]);
  const storage = { getItem: k => k.endsWith("/one") ? JSON.stringify({ranges}) : null };
  const first = {video_id: "one", start_seconds: 0, end_seconds: 60};
  const next = {video_id: "one", start_seconds: 60, end_seconds: 120};
  expect(planWatch(storage,"s",[first,first])).toMatchObject({watched:35,total:60});
  expect(planWatch(storage,"s",[next,{...first,video_id:"two"}])).toMatchObject({watched:25,total:120});
  expect(coverage([[0,97.99]], [[0,100]]).complete).toBe(false);
  expect(coverage([[0,98]], [[0,100]]).complete).toBe(true);
});
