type MetricStatProps = {
  label: string;
  value: number | string | null;
  hint: string;
  accent?: boolean;
  loading?: boolean;
  onClick?: () => void;
};

const numberFormatter = new Intl.NumberFormat("zh-CN");

/**
 * Adapted from person_dashboard's MIT-licensed MetricStat.
 * Missing data stays missing instead of being rendered as a fabricated zero.
 */
export default function MetricStat({
  label,
  value,
  hint,
  accent = false,
  loading = false,
  onClick,
}: MetricStatProps) {
  const className = `home-metric${accent ? " home-metric-accent" : ""}${loading ? " is-loading" : ""}`;
  const content = (
    <>
      <span className="home-metric-label">{label}</span>
      <strong className="home-metric-value">
        {value === null ? "—" : typeof value === "number" ? numberFormatter.format(value) : value}
      </strong>
      <span className="home-metric-hint">{hint}</span>
    </>
  );
  return onClick ? (
    <button type="button" className={className} onClick={onClick}>
      {content}
    </button>
  ) : (
    <div className={className}>{content}</div>
  );
}
