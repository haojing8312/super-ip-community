import type { Lead } from "../LeadWorkspace";
import type { Account } from "../LeadExecution";

export default function LeadRadar(props: {
  rows: Lead[];
  accounts: Account[];
  initialPlatform: string;
  initialAccount: string;
  error: string;
  onClose: () => void;
  onInspect: (row: Lead) => void;
}): import("react").ReactElement;
