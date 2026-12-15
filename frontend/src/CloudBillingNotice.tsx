import { formatPoints } from "./points";
import { useEffect, useState, type ReactNode } from "react";
import { cloudMediaApi, cloudPointsChanged, type CloudBillingInfo } from "./cloud-media-api";
import "./cloud-billing-notice.css";

function pointsKnown(value: string | number | undefined): value is string | number {
  return value !== undefined && String(value).trim() !== "" && Number.isFinite(Number(value)) && Number(value) >= 0;
}
export default function CloudBillingNotice({ billing: snapshot, jobId }: { billing?: CloudBillingInfo; jobId?: string }) {
  return null;
}
