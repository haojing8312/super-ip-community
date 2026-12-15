import PublishPreparationWorkspace from "./PublishPreparationWorkspace";

export default function AiEditPublishStage({ projectId, ...props }: {
  projectId: string; userId: string; onBack: () => void; onAuthError: (error: unknown) => void; onOpenSettings: () => void;
}) {
  return <PublishPreparationWorkspace source_kind="ai_edit" source_id={projectId} {...props} />;
}
