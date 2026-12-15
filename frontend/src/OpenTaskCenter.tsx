/** Navigation only; never submits or controls a task. */
export default function OpenTaskCenter() {
  return <button type="button" className="pd-text-button" onClick={()=>window.dispatchEvent(new Event('superip-open-task-center'))}>任务中心</button>;
}
