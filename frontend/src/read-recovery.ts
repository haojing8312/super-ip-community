import { ApiError } from "./api";

export const readRetryDelays = [2000, 5000, 10000, 20000, 30000];
export function canRetryRead(error: unknown) {
  return error instanceof ApiError && (error.status === 0 ||
    (error.code === "control_unavailable" && [502, 503, 504].includes(error.status)));
}
