import type { AppMenuEntry } from "../../AppChrome";
import type { Lead } from "../../LeadWorkspace";
import type { Account, Item } from "../../LeadExecution";

export default function LeadRadar(props: {
  rows: Lead[];
  accounts: Account[];
  initialPlatform: string;
  initialAccount: string;
  queue: Item[];
  error: boolean;
  onClose: () => void;
  fromHome: boolean;
  canNavigate: (entry: AppMenuEntry) => boolean;
  onLaunch: (entry: AppMenuEntry) => void;
  onSpider?: (platform: string, account: string) => void;
  onOverview: () => void;
  onInspect: (row: Lead) => void;
}): import("react").ReactElement;
