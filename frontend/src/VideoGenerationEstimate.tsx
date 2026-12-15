import type { CloudCapabilities } from "./cloud-media-api";
import { estimateDurationPoints, formatPoints } from "./points";
import "./photo-generation-estimate.css";
export default function VideoGenerationEstimate({duration,capabilities}:{duration?:number;capabilities?:CloudCapabilities}){
 return <aside className="photo-generation-estimate"><h4>视频生成</h4><p>音视频将通过 RunningHub 临时交付给火爆熊，服务可能收费。</p></aside>;
}
