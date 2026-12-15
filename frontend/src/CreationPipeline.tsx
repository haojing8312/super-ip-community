import type { WorkbenchDestination } from "./WorkbenchHome";

export type CreationPipelineStage = {
  id: string;
  label: string;
  value: string;
  detail: string;
  state: "ready" | "active" | "attention" | "pending" | "loading" | "error";
  destination: WorkbenchDestination;
};

export default function CreationPipeline({
  stages,
  onSelect,
}: {
  stages: CreationPipelineStage[];
  onSelect: (stage: CreationPipelineStage) => void;
}) {
  return (
    <section className="creation-pipeline" aria-labelledby="creation-pipeline-title">
      <header className="creation-pipeline-head">
        <div>
          <h2 id="creation-pipeline-title">各阶段进度</h2>
        </div>

      </header>
      <ol className="creation-pipeline-track">
        {stages.map((stage) => (
          <li key={stage.id} data-state={stage.state}>
            <button type="button" onClick={() => onSelect(stage)} aria-label={`${stage.label}，${stage.value}，${stage.detail}`}>
              <span className="creation-pipeline-label"><i aria-hidden="true" />{stage.label}</span>
              <strong>{stage.value}</strong>
              <small>{stage.detail}</small>
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}
