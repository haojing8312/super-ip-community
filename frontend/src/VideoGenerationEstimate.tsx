import type { CloudCapabilities } from "./cloud-media-api";
import { estimateDurationPoints, formatPoints } from "./points";
import "./photo-generation-estimate.css";
export default function VideoGenerationEstimate({duration,capabilities}:{duration?:number;capabilities?:CloudCapabilities}){
 return <aside className="photo-generation-estimate"><h4>视频生成</h4><p>使用超级 IP API 时音视频会上传至资源站，使用厂商直连时会经 RunningHub 临时上传。生成可能收费。</p></aside>;
}
