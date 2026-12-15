import MaterialBrowser from "./MaterialBrowser";
export type { MaterialCategory, MaterialItem } from "./material-library-api";
export default function MaterialManagement({ active, onAuthError, onUse, onOpenScript }: { onOpenScript?: (projectId: string) => void; active: boolean; onAuthError: (error: unknown) => void; onUse?: (items: import("./material-library-api").MaterialRef[]) => void }) {
  return <MaterialBrowser active={active} onAuthError={onAuthError} onUse={onUse} onOpenScript={onOpenScript} />;
}
