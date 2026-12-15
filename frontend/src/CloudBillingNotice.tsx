import { formatPoints } from "./points";
import { useState } from "react";
import { useConfirmDialog } from "./ConfirmDialog";
import { cloudMediaApi, cloudPointsChanged, type CloudBillingInfo } from "./cloud-media-api";
import "./cloud-billing-notice.css";

export default function CloudBillingNotice({ billing, jobId }: { billing?: CloudBillingInfo; jobId?: string }) {
  const confirm = useConfirmDialog();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  if (!jobId || !billing) return null;
  if (billing.status === "awaiting_cost") return <p role="status">正在核对本次费用，请勿重新提交。</p>;
  if (billing.status === "awaiting_funds")
    return <p role="status">结算等待补足积分，请在 WorkBuddy 资源站核对原任务。</p>;
  const amount = billing.finalPoints;
  if (billing.status === "captured" && amount != null) {
    const held = billing.reservedPoints;
    return <p className="cloud-help">
      {held != null && <>预留 {formatPoints(held)} 积分 · </>}已结算 {formatPoints(amount)} 积分
    </p>;
  }
  if (billing.status === "reserved" && billing.reservedPoints != null)
    return <p className="cloud-help">已预留 {formatPoints(billing.reservedPoints)} 积分，等待结算。</p>;
  if (
    billing.status !== "awaiting_confirmation" ||
    amount == null ||
    !Number.isFinite(Number(amount)) ||
    Number(amount) < 0
  )
    return null;
  return (
    <div className="cloud-cost-summary-slot" role="status">
      <button
        type="button"
        className="text-button"
        disabled={busy}
        onClick={async () => {
          if (
            !(await confirm({
              title: "确认本次结算？",
              message: "最终总额为 " + amount + " 积分，已预留部分将计入结算。不会重新生成。",
              confirmLabel: "确认结算",
              cancelLabel: "暂不确认",
            }))
          )
            return;
          setBusy(true);
          try {
            await cloudMediaApi.confirmBilling(jobId, amount);
            cloudPointsChanged();
            setNotice("已提交结算，请刷新查看原任务。");
          } catch (e) {
            setNotice(e instanceof Error ? e.message : "请核对原任务。");
          } finally {
            setBusy(false);
          }
        }}
      >
        核对最终费用 · {amount} 积分
      </button>
      {notice}
    </div>
  );
}
