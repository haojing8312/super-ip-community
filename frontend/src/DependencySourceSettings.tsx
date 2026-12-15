import type { DependencySources } from './api';

export const defaultDependencySources: DependencySources = {
  python_primary: 'https://pypi.tuna.tsinghua.edu.cn/simple/', python_backup: 'https://pypi.org/simple/',
  npm_primary: 'https://registry.npmmirror.com/', npm_backup: 'https://registry.npmjs.org/',
  owned_cache_manifest: '', owned_cache_sha256: '',
  download_hosts: '',
};
const fields: [keyof DependencySources, string][] = [
  ['python_primary', 'Python 主源'], ['python_backup', 'Python 备用源'],
  ['npm_primary', 'npm 主源'], ['npm_backup', 'npm 备用源'],
  ['owned_cache_manifest', '自有缓存清单地址（可选）'], ['owned_cache_sha256', '自有缓存清单 SHA256'],
  ['download_hosts', '镜像的额外下载域名（可选，英文逗号分隔）'],
];

export default function DependencySourceSettings({ value, onChange }: { value?: DependencySources; onChange: (value: DependencySources) => void }) {
  const current = value || defaultDependencySources;
  return <section className="md-field-group" aria-labelledby="dependency-source-title">
    <h3 id="dependency-source-title">模板依赖下载</h3>
    <p>优先复用本机已校验文件，再依次尝试自有缓存、主源、备用源和官方源。切换下载地址时保留原版本和校验。</p>
    <div className="md-field-grid">{fields.map(([key, label]) => <div className="md-field" key={key}>
      <label htmlFor={`dependency-${key}`}>{label}</label>
      <input id={`dependency-${key}`} type={['owned_cache_sha256','download_hosts'].includes(key) ? 'text' : 'url'} value={current[key] || ''} spellCheck={false}
        placeholder={key === 'owned_cache_sha256' ? '64 位摘要，与清单地址一起填写' : key === 'download_hosts' ? 'cdn.example.com' : 'https://…'}
        onChange={event => onChange({ ...current, [key]: event.target.value })} />
    </div>)}</div>
    <p className="footnote">保存后用于新任务；进行中和继续执行的原任务保留原配置。这里只配置模板下载，不修改系统的 pip/npm 设置。自有缓存未配置时仍可使用主备源。</p>
  </section>;
}
