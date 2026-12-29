import { useWorkspaceRuntime } from "../../../runtime/WorkspaceProvider";
import { WorkspaceStateBlock } from "../shared/WorkspaceStateBlock";
import { SeriesDigest } from "./SeriesDigest";

export function WorkspaceSeriesOverviewView({ activeSeries, onOpenVideoOverview, onPlay, onAvailability }) {
  const { host } = useWorkspaceRuntime();
  if (!activeSeries.videos.length) {
    return <WorkspaceStateBlock title="系列暂无视频" description="添加视频后可在这里阅读系列概括。" dashed />;
  }
  if (!host.features?.seriesDigest) {
    return <WorkspaceStateBlock title="当前版本未开放全局概括" description="在左侧选择视频，查看单集 AI 概括。" />;
  }
  return (
    <div className="mx-auto w-full max-w-3xl pb-24">
      <SeriesDigest key={activeSeries.id} series={activeSeries} onOpenVideo={onOpenVideoOverview} onPlay={onPlay} onAvailability={onAvailability} />
    </div>
  );
}
