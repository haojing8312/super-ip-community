import { ApiError } from "./api";
import { cloudMediaApi, type CloudContext, type CloudJob } from "./cloud-media-api";
import { clearCloudIntent, readCloudIntents } from "./cloud-submission-intents";
import { acceptedProductionJob, productionApi, type ProductionJob } from "./production-api";

function verificationFailure(failure: unknown): ApiError {
  return failure instanceof ApiError ? new ApiError(failure.status, "submission_verification_failed", failure.message) : new ApiError(502, "submission_verification_failed", "暂时无法获取上次任务的提交结果，请稍后再试。");
}

/** Recover through the original business route so the remote execution identity stays fixed. */
export async function recoverCloudSubmission(context: CloudContext, requestId: string): Promise<{ job?: CloudJob; production_job?: ProductionJob }> {
  const accountId = context.user_id || "";
  const local = readCloudIntents(accountId).find(item => item.request_id === requestId);
  if (local?.production_payload) {
    const payload = local.production_payload;
    let existing;
    try { existing = (await productionApi.jobs(payload.project_id)).items.find(item => item.request_id === requestId); }
    catch (failure) { throw verificationFailure(failure); }
    const result = existing ? acceptedProductionJob({ job: existing }, payload) : await productionApi.start(payload);
    clearCloudIntent(accountId, requestId);
    return { production_job: result.job };
  }
  let result;
  try { result = await cloudMediaApi.recover(requestId); }
  catch (failure) {
    if (!(failure instanceof ApiError && failure.status === 404 && failure.code === "submission_not_found" && local)) {
      if (failure instanceof ApiError && [401, 403, 404].includes(failure.status)) throw verificationFailure(failure);
      throw failure;
    }
    result = await cloudMediaApi.start({ request_id: local.request_id, quote_id: local.quote_id, accepted_points: local.accepted_points });
  }
  clearCloudIntent(accountId, requestId);
  return result;
}
