/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2,
  Copy,
  Database,
  Download,
  FileCode2,
  FileText,
  FolderOpen,
  Play,
  ShieldCheck,
  Terminal,
} from 'lucide-react';

type ActiveSection = 'explorer' | 'sandbox' | 'sql' | 'tests';

interface SkillFileEntry {
  path: string;
  size: number;
}

interface DatasetDescriptor {
  id: string;
  name: string;
  filename: string;
  description: string;
}

interface OverviewResponse {
  skillName: string;
  zipFilename: string;
  zipAvailable: boolean;
  zipBytes: number;
  fileCount: number;
  files: SkillFileEntry[];
  datasets: DatasetDescriptor[];
}

interface ProfileColumn {
  name: string;
  inferred_type: string;
  non_null_count: number;
  missing_count: number;
  missing_pct: number;
  unique_count: number;
  is_potential_identifier: boolean;
  is_potential_pii: boolean;
  sample_values: unknown[];
}

interface InspectResponse {
  trust_boundary: string;
  data: {
    row_count: number;
    column_count: number;
    source_format: string;
    duplicate_rows: number;
    potential_pii_columns: string[];
    quality_warnings: string[];
    columns: ProfileColumn[];
    preview_rows_masked: Record<string, unknown>[];
  };
}

interface AnalyzeResponse {
  analysis: {
    data: {
      descriptive_statistics: Record<
        string,
        {
          count: number;
          min: number;
          max: number;
          mean: number;
          median: number;
          std_dev: number;
        }
      >;
      measured_facts: string[];
      recommendations: string[];
      limitations_and_methodology: string[];
      outliers: Record<string, { iqr_outlier_count: number; z_score_outlier_count: number }>;
    };
  };
  chart: {
    chart_type: string;
    title: string;
    svg: string;
  };
}

interface SqlResponse {
  engine?: string;
  sql_hash?: string;
  row_count?: number;
  columns?: string[];
  rows?: Record<string, unknown>[];
  error?: string;
}

const SQL_PRESETS = [
  {
    label: 'Top Regions by Revenue',
    dataset: 'enterprise_sales',
    query:
      'SELECT region, COUNT(*) AS orders, SUM(revenue) AS total_revenue, ROUND(AVG(revenue), 2) AS avg_order FROM data GROUP BY region ORDER BY total_revenue DESC',
  },
  {
    label: 'Monthly Revenue Trend',
    dataset: 'enterprise_sales',
    query:
      "SELECT SUBSTR(order_date, 1, 7) AS month, SUM(revenue) AS monthly_revenue FROM data GROUP BY 1 ORDER BY 1 ASC",
  },
  {
    label: 'Blocked: DROP TABLE Test',
    dataset: 'enterprise_sales',
    query: 'DROP TABLE data',
  },
  {
    label: 'Blocked: Host File Read Test',
    dataset: 'enterprise_sales',
    query: "SELECT * FROM read_csv('/etc/passwd')",
  },
];

export default function App() {
  const [section, setSection] = useState<ActiveSection>('explorer');
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [selectedPath, setSelectedPath] = useState<string>('SKILL.md');
  const [fileContent, setFileContent] = useState<string>('');
  const [fileLoading, setFileLoading] = useState<boolean>(false);
  const [copiedPath, setCopiedPath] = useState<boolean>(false);

  const [datasetId, setDatasetId] = useState<string>('enterprise_sales');
  const [inspectData, setInspectData] = useState<InspectResponse | null>(null);
  const [analyzeData, setAnalyzeData] = useState<AnalyzeResponse | null>(null);
  const [reportHtml, setReportHtml] = useState<string | null>(null);
  const [sandboxBusy, setSandboxBusy] = useState<boolean>(false);
  const [sandboxError, setSandboxError] = useState<string | null>(null);

  const [sqlText, setSqlText] = useState<string>(SQL_PRESETS[0].query);
  const [sqlResult, setSqlResult] = useState<SqlResponse | null>(null);
  const [sqlBusy, setSqlBusy] = useState<boolean>(false);

  const [testOutput, setTestOutput] = useState<string>('');
  const [testPassed, setTestPassed] = useState<boolean | null>(null);
  const [testBusy, setTestBusy] = useState<boolean>(false);

  useEffect(() => {
    fetch('/api/skill/overview')
      .then((r) => r.json())
      .then((data: OverviewResponse) => {
        setOverview(data);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!selectedPath) return;
    setFileLoading(true);
    fetch(`/api/skill/file?path=${encodeURIComponent(selectedPath)}`)
      .then((r) => r.json())
      .then((data) => {
        setFileContent(data.content ?? '');
      })
      .finally(() => setFileLoading(false));
  }, [selectedPath]);

  const groupedFiles = useMemo(() => {
    const groups: Record<string, SkillFileEntry[]> = {
      Root: [],
      'scripts/': [],
      'references/': [],
      'templates/': [],
      'tests/': [],
    };
    for (const f of overview?.files ?? []) {
      if (f.path.startsWith('scripts/')) groups['scripts/'].push(f);
      else if (f.path.startsWith('references/')) groups['references/'].push(f);
      else if (f.path.startsWith('templates/')) groups['templates/'].push(f);
      else if (f.path.startsWith('tests/')) groups['tests/'].push(f);
      else groups.Root.push(f);
    }
    return groups;
  }, [overview]);

  async function handleCopyFile() {
    if (!fileContent) return;
    await navigator.clipboard.writeText(fileContent);
    setCopiedPath(true);
    setTimeout(() => setCopiedPath(false), 1800);
  }

  async function handleRunSandbox() {
    setSandboxBusy(true);
    setSandboxError(null);
    setReportHtml(null);
    try {
      const [inspRes, analRes] = await Promise.all([
        fetch('/api/demo/inspect', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ datasetId }),
        }),
        fetch('/api/demo/analyze', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ datasetId }),
        }),
      ]);
      const inspJson = await inspRes.json();
      const analJson = await analRes.json();
      if (!inspRes.ok) throw new Error(inspJson.error || 'Inspection failed');
      if (!analRes.ok) throw new Error(analJson.error || 'Analysis failed');
      setInspectData(inspJson);
      setAnalyzeData(analJson);
    } catch (err) {
      setSandboxError(err instanceof Error ? err.message : 'Execution failed');
    } finally {
      setSandboxBusy(false);
    }
  }

  async function handleGenerateReport() {
    setSandboxBusy(true);
    setSandboxError(null);
    try {
      const res = await fetch('/api/demo/report', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ datasetId }),
      });
      const json = await res.json();
      if (!res.ok) throw new Error(json.error || 'Report generation failed');
      setReportHtml(json.html);
    } catch (err) {
      setSandboxError(err instanceof Error ? err.message : 'Report generation failed');
    } finally {
      setSandboxBusy(false);
    }
  }

  async function handleRunSql(overrideQuery?: string) {
    const queryToRun = overrideQuery ?? sqlText;
    setSqlBusy(true);
    try {
      const res = await fetch('/api/demo/sql', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ datasetId, query: queryToRun }),
      });
      const json: SqlResponse = await res.json();
      setSqlResult(json);
    } catch {
      setSqlResult({ error: 'Unable to reach local SQL runner.' });
    } finally {
      setSqlBusy(false);
    }
  }

  async function handleRunTests() {
    setTestBusy(true);
    try {
      const res = await fetch('/api/skill/run-tests', { method: 'POST' });
      const json = await res.json();
      setTestPassed(Boolean(json.passed));
      setTestOutput(json.output || '');
    } catch {
      setTestPassed(false);
      setTestOutput('Failed to execute test suite.');
    } finally {
      setTestBusy(false);
    }
  }

  const zipKb = overview ? (overview.zipBytes / 1024).toFixed(1) : '—';

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900 flex flex-col">
      {/* Top Bar Contract: Brand wordmark — 4 single-line nav links — 1 primary CTA */}
      <header className="sticky top-0 z-30 bg-white border-b border-slate-200 px-6 h-16 flex items-center justify-between gap-8">
        <a
          href="#top"
          onClick={(e) => {
            e.preventDefault();
            setSection('explorer');
          }}
          className="font-display text-lg font-bold tracking-tight text-slate-900 whitespace-nowrap shrink-0"
        >
          IntelliData AI Skill
        </a>

        <nav className="flex items-center gap-6 overflow-x-auto">
          {(
            [
              ['explorer', 'Package Explorer'],
              ['sandbox', 'Analytics Sandbox'],
              ['sql', 'SQL Engine'],
              ['tests', 'Test Suite'],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setSection(id)}
              className={`text-sm font-medium py-1.5 border-b-2 transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                section === id
                  ? 'border-teal-700 text-teal-800'
                  : 'border-transparent text-slate-600 hover:text-slate-900'
              }`}
            >
              {label}
            </button>
          ))}
        </nav>

        <div className="shrink-0">
          <a
            href="/api/skill/download"
            download="IntelliData-AI-Enterprise-Skill.zip"
            className="inline-flex items-center gap-2 px-4 py-2 text-xs font-semibold text-white bg-teal-700 hover:bg-teal-800 rounded-md transition-colors whitespace-nowrap shrink-0"
          >
            <Download className="w-3.5 h-3.5" />
            Download Skill ZIP
          </a>
        </div>
      </header>

      {/* Main Content */}
      <main className="flex-1 max-w-[1400px] w-full mx-auto px-6 py-8 space-y-6">
        {/* Compact Summary Strip */}
        <section className="bg-white border border-slate-200 rounded-lg px-6 py-5 flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4">
          <div className="space-y-1">
            <h1 className="font-display text-2xl font-bold text-slate-900">
              Enterprise Local Data Analytics Agent Skill
            </h1>
            <p className="text-sm text-slate-600 max-w-3xl">
              Self-contained Python 3.11+ package for CSV, XLSX, JSON, and NDJSON profiling, non-destructive cleaning,
              DuckDB read-only SQL, statistical EDA, SVG/PNG charting, and HTML/XLSX/PDF reporting.
            </p>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500 pt-1 tabular-nums">
              <span>Archive: IntelliData-AI-Enterprise-Skill.zip</span>
              <span aria-hidden="true">&middot;</span>
              <span>Size: {zipKb} KB (50 MB cap)</span>
              <span aria-hidden="true">&middot;</span>
              <span>Packaged files: {overview?.fileCount ?? 28}</span>
              <span aria-hidden="true">&middot;</span>
              <span>Root entry: SKILL.md</span>
            </div>
          </div>

          <div className="flex items-center gap-3 shrink-0">
            <button
              type="button"
              onClick={() => {
                setSection('sandbox');
                handleRunSandbox();
              }}
              className="px-4 py-2 text-xs font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
            >
              Launch Live Demo
            </button>
          </div>
        </section>

        {/* SECTION 1: Package Explorer */}
        {section === 'explorer' && (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
            <aside className="lg:col-span-4 bg-white border border-slate-200 rounded-lg overflow-hidden">
              <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between">
                <div className="flex items-center gap-2 text-sm font-semibold text-slate-800">
                  <FolderOpen className="w-4 h-4 text-teal-700" />
                  <span>Skill Archive Contents</span>
                </div>
                <span className="text-xs text-slate-500 font-mono tabular-nums">{overview?.fileCount ?? 0} files</span>
              </div>
              <div className="max-h-[600px] overflow-y-auto divide-y divide-slate-100">
                {Object.entries(groupedFiles).map(([group, entries]) =>
                  entries.length === 0 ? null : (
                    <div key={group} className="py-2">
                      <div className="px-4 py-1 text-xs font-semibold text-slate-500">{group}</div>
                      {entries.map((entry) => {
                        const active = selectedPath === entry.path;
                        const label = group === 'Root' ? entry.path : entry.path.slice(group.length);
                        return (
                          <button
                            key={entry.path}
                            type="button"
                            onClick={() => setSelectedPath(entry.path)}
                            className={`w-full text-left px-4 py-1.5 text-xs flex items-center justify-between transition-colors cursor-pointer ${
                              active
                                ? 'bg-teal-50 text-teal-900 font-semibold'
                                : 'text-slate-700 hover:bg-slate-50'
                            }`}
                          >
                            <span className="truncate font-mono">{label}</span>
                            <span className="text-[11px] text-slate-400 font-mono tabular-nums ml-2 shrink-0">
                              {(entry.size / 1024).toFixed(1)} KB
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ),
                )}
              </div>
            </aside>

            <section className="lg:col-span-8 bg-white border border-slate-200 rounded-lg overflow-hidden">
              <div className="px-5 py-3 border-b border-slate-200 flex items-center justify-between gap-4">
                <div className="flex items-center gap-2 min-w-0">
                  {selectedPath.endsWith('.py') ? (
                    <FileCode2 className="w-4 h-4 text-teal-700 shrink-0" />
                  ) : (
                    <FileText className="w-4 h-4 text-teal-700 shrink-0" />
                  )}
                  <span className="font-mono text-sm font-medium text-slate-900 truncate">{selectedPath}</span>
                </div>
                <button
                  type="button"
                  onClick={handleCopyFile}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
                >
                  <Copy className="w-3.5 h-3.5" />
                  {copiedPath ? 'Copied' : 'Copy Source'}
                </button>
              </div>
              <div className="p-5 bg-slate-950 text-slate-100 max-h-[600px] overflow-auto">
                {fileLoading ? (
                  <p className="text-xs font-mono text-slate-400">Loading file contents...</p>
                ) : (
                  <pre className="text-xs leading-relaxed font-mono whitespace-pre-wrap break-words">{fileContent}</pre>
                )}
              </div>
            </section>
          </div>
        )}

        {/* SECTION 2: Analytics Sandbox */}
        {section === 'sandbox' && (
          <div className="space-y-6">
            <div className="bg-white border border-slate-200 rounded-lg p-5 flex flex-col md:flex-row md:items-center justify-between gap-4">
              <div className="flex flex-wrap items-center gap-3">
                <label htmlFor="dataset-select" className="text-xs font-semibold text-slate-700">
                  Synthetic Dataset
                </label>
                <select
                  id="dataset-select"
                  value={datasetId}
                  onChange={(e) => setDatasetId(e.target.value)}
                  className="px-3 py-2 text-sm border border-slate-300 rounded-md bg-white text-slate-900"
                >
                  {(overview?.datasets ?? []).map((ds) => (
                    <option key={ds.id} value={ds.id}>
                      {ds.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  disabled={sandboxBusy}
                  onClick={handleRunSandbox}
                  className="inline-flex items-center gap-2 px-4 py-2 text-xs font-semibold text-white bg-teal-700 hover:bg-teal-800 disabled:opacity-50 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
                >
                  <Play className="w-3.5 h-3.5" />
                  {sandboxBusy ? 'Executing Python Skill...' : 'Inspect & Analyze'}
                </button>
                <button
                  type="button"
                  disabled={sandboxBusy}
                  onClick={handleGenerateReport}
                  className="inline-flex items-center gap-2 px-4 py-2 text-xs font-medium text-slate-800 bg-slate-100 hover:bg-slate-200 disabled:opacity-50 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
                >
                  <FileText className="w-3.5 h-3.5" />
                  Generate HTML Report
                </button>
              </div>
            </div>

            {sandboxError && (
              <div className="bg-red-50 border border-red-200 text-red-800 text-sm px-4 py-3 rounded-lg">
                {sandboxError}
              </div>
            )}

            {!inspectData && !sandboxBusy && (
              <div className="bg-white border border-slate-200 rounded-lg p-10 text-center space-y-3">
                <p className="text-sm text-slate-600">
                  Click Inspect &amp; Analyze to execute <code className="font-mono">inspect_data.py</code>,{' '}
                  <code className="font-mono">analyze_data.py</code>, and{' '}
                  <code className="font-mono">visualize_data.py</code> locally in an isolated temporary workspace.
                </p>
              </div>
            )}

            {inspectData && analyzeData && (
              <div className="space-y-6">
                {/* Summary KPI Row */}
                <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
                  {[
                    ['Total Rows', inspectData.data.row_count.toLocaleString()],
                    ['Columns', String(inspectData.data.column_count)],
                    ['Duplicate Rows', String(inspectData.data.duplicate_rows)],
                    ['PII Columns Masked', String(inspectData.data.potential_pii_columns.length)],
                  ].map(([label, val]) => (
                    <div key={label} className="bg-white border border-slate-200 rounded-lg px-5 py-4">
                      <div className="text-xs text-slate-500">{label}</div>
                      <div className="text-2xl font-bold font-mono tabular-nums text-slate-900 mt-1">{val}</div>
                    </div>
                  ))}
                </div>

                {/* Schema & PII Table */}
                <div className="bg-white border border-slate-200 rounded-lg overflow-hidden">
                  <div className="px-5 py-3 border-b border-slate-200 flex items-center justify-between">
                    <h2 className="text-sm font-semibold text-slate-900">
                      Schema Profile &amp; Privacy Masking ({inspectData.trust_boundary})
                    </h2>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs">
                      <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
                        <tr>
                          <th className="text-left px-4 py-2.5 font-semibold">Column</th>
                          <th className="text-left px-4 py-2.5 font-semibold">Inferred Type</th>
                          <th className="text-right px-4 py-2.5 font-semibold">Unique</th>
                          <th className="text-right px-4 py-2.5 font-semibold">Missing</th>
                          <th className="text-left px-4 py-2.5 font-semibold">Privacy</th>
                          <th className="text-left px-4 py-2.5 font-semibold">Masked Samples</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {inspectData.data.columns.map((col) => (
                          <tr key={col.name} className="hover:bg-slate-50">
                            <td className="px-4 py-2.5 font-mono font-medium text-slate-900">{col.name}</td>
                            <td className="px-4 py-2.5 text-slate-600">{col.inferred_type}</td>
                            <td className="px-4 py-2.5 text-right font-mono tabular-nums">{col.unique_count}</td>
                            <td className="px-4 py-2.5 text-right font-mono tabular-nums">
                              {col.missing_count} ({col.missing_pct}%)
                            </td>
                            <td className="px-4 py-2.5 text-slate-700">
                              {col.is_potential_pii ? 'PII Masked' : col.is_potential_identifier ? 'Identifier' : 'Standard'}
                            </td>
                            <td className="px-4 py-2.5 font-mono text-slate-500">
                              {col.sample_values.map(String).join(', ')}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                {/* Measured Facts & Local SVG Chart */}
                <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
                  <div className="lg:col-span-5 bg-white border border-slate-200 rounded-lg p-5 space-y-4">
                    <h2 className="text-sm font-semibold text-slate-900">Measured Analytical Findings</h2>
                    <ul className="space-y-2 text-xs text-slate-700 list-disc pl-4">
                      {analyzeData.analysis.data.measured_facts.map((fact, idx) => (
                        <li key={idx}>{fact}</li>
                      ))}
                    </ul>
                    <h3 className="text-xs font-semibold text-slate-900 pt-2">Evidence-Based Recommendations</h3>
                    <ul className="space-y-2 text-xs text-slate-600 list-disc pl-4">
                      {analyzeData.analysis.data.recommendations.map((rec, idx) => (
                        <li key={idx}>{rec}</li>
                      ))}
                    </ul>
                  </div>

                  <div className="lg:col-span-7 bg-white border border-slate-200 rounded-lg p-5 space-y-3">
                    <div className="flex items-center justify-between">
                      <h2 className="text-sm font-semibold text-slate-900">{analyzeData.chart.title}</h2>
                      <span className="text-xs text-slate-500 font-mono">{analyzeData.chart.chart_type} (local SVG)</span>
                    </div>
                    <img
                      src={`data:image/svg+xml;utf8,${encodeURIComponent(analyzeData.chart.svg)}`}
                      alt={analyzeData.chart.title}
                      className="w-full h-auto border border-slate-100 rounded bg-white"
                    />
                  </div>
                </div>
              </div>
            )}

            {reportHtml && (
              <div className="bg-white border border-slate-200 rounded-lg overflow-hidden">
                <div className="px-5 py-3 border-b border-slate-200 flex items-center justify-between">
                  <h2 className="text-sm font-semibold text-slate-900">
                    Generated HTML Executive Report (Sandboxed Preview)
                  </h2>
                  <span className="text-xs text-slate-500">XSS-escaped via generate_report.py</span>
                </div>
                <iframe
                  title="IntelliData Generated HTML Report"
                  srcDoc={reportHtml}
                  sandbox="allow-same-origin"
                  className="w-full h-[560px] bg-white"
                />
              </div>
            )}
          </div>
        )}

        {/* SECTION 3: SQL Engine */}
        {section === 'sql' && (
          <div className="space-y-6">
            <div className="bg-white border border-slate-200 rounded-lg p-5 space-y-4">
              <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <Database className="w-4 h-4 text-teal-700" />
                  <h2 className="text-sm font-semibold text-slate-900">
                    DuckDB Read-Only Analytical SQL Console
                  </h2>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {SQL_PRESETS.map((preset) => (
                    <button
                      key={preset.label}
                      type="button"
                      onClick={() => {
                        setDatasetId(preset.dataset);
                        setSqlText(preset.query);
                        handleRunSql(preset.query);
                      }}
                      className="px-3 py-1.5 text-xs font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
              </div>

              <textarea
                value={sqlText}
                onChange={(e) => setSqlText(e.target.value)}
                rows={4}
                aria-label="SQL query input"
                className="w-full p-3 text-xs font-mono bg-slate-950 text-slate-100 rounded-md border border-slate-800 focus:outline-none focus:ring-2 focus:ring-teal-600"
              />

              <div className="flex items-center justify-between">
                <span className="text-xs text-slate-500">
                  Registered table: <code className="font-mono">data</code> &middot; Enforced by{' '}
                  <code className="font-mono">sqlglot</code> AST validation &amp; DuckDB external-access lock
                </span>
                <button
                  type="button"
                  disabled={sqlBusy}
                  onClick={() => handleRunSql()}
                  className="inline-flex items-center gap-2 px-4 py-2 text-xs font-semibold text-white bg-teal-700 hover:bg-teal-800 disabled:opacity-50 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
                >
                  <Play className="w-3.5 h-3.5" />
                  {sqlBusy ? 'Executing...' : 'Run Read-Only Query'}
                </button>
              </div>
            </div>

            {sqlResult && (
              <div className="bg-white border border-slate-200 rounded-lg overflow-hidden">
                {sqlResult.error ? (
                  <div className="p-5 bg-amber-50 border-b border-amber-200 flex items-start gap-3">
                    <ShieldCheck className="w-5 h-5 text-amber-700 shrink-0 mt-0.5" />
                    <div className="space-y-1">
                      <div className="text-sm font-semibold text-amber-900">SQL Security / Validation Block</div>
                      <div className="text-xs font-mono text-amber-800">{sqlResult.error}</div>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="px-5 py-3 border-b border-slate-200 flex items-center justify-between text-xs text-slate-600">
                      <span>
                        Engine: <strong className="text-slate-900">{sqlResult.engine}</strong> &middot; Hash:{' '}
                        <code className="font-mono">{sqlResult.sql_hash}</code>
                      </span>
                      <span className="font-mono tabular-nums">{sqlResult.row_count ?? 0} rows returned</span>
                    </div>
                    <div className="overflow-x-auto">
                      <table className="w-full text-xs">
                        <thead className="bg-slate-50 text-slate-600 border-b border-slate-200">
                          <tr>
                            {(sqlResult.columns ?? []).map((col) => (
                              <th key={col} className="text-left px-4 py-2.5 font-mono font-semibold">
                                {col}
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {(sqlResult.rows ?? []).map((row, rIdx) => (
                            <tr key={rIdx} className="hover:bg-slate-50">
                              {(sqlResult.columns ?? []).map((col) => (
                                <td key={col} className="px-4 py-2.5 font-mono tabular-nums text-slate-800">
                                  {String(row[col] ?? '')}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </div>
            )}
          </div>
        )}

        {/* SECTION 4: Test Suite */}
        {section === 'tests' && (
          <div className="bg-white border border-slate-200 rounded-lg p-6 space-y-5">
            <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <Terminal className="w-4 h-4 text-teal-700" />
                  <h2 className="text-sm font-semibold text-slate-900">Automated Pytest Verification Suite</h2>
                </div>
                <p className="text-xs text-slate-600">
                  Executes all 7 test modules covering CSV/XLSX/JSON ingestion, statistics, cleaning, DuckDB SQL
                  security, filesystem/macro/XSS/formula defenses, reporting, and 50,000-row chunked performance.
                </p>
              </div>
              <button
                type="button"
                disabled={testBusy}
                onClick={handleRunTests}
                className="inline-flex items-center gap-2 px-4 py-2 text-xs font-semibold text-white bg-teal-700 hover:bg-teal-800 disabled:opacity-50 rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer"
              >
                <Play className="w-3.5 h-3.5" />
                {testBusy ? 'Running Pytest...' : 'Run All Automated Tests'}
              </button>
            </div>

            {testPassed !== null && (
              <div
                className={`px-4 py-2.5 rounded-md border text-xs font-medium flex items-center gap-2 ${
                  testPassed
                    ? 'bg-emerald-50 border-emerald-200 text-emerald-900'
                    : 'bg-red-50 border-red-200 text-red-900'
                }`}
              >
                <CheckCircle2 className="w-4 h-4 shrink-0" />
                <span>{testPassed ? 'All automated tests passed cleanly.' : 'One or more tests failed.'}</span>
              </div>
            )}

            <pre className="p-4 bg-slate-950 text-slate-100 rounded-md text-xs font-mono max-h-[500px] overflow-auto whitespace-pre-wrap">
              {testOutput || 'Click "Run All Automated Tests" to execute pytest against IntelliData-AI-Skill/tests.'}
            </pre>
          </div>
        )}
      </main>
    </div>
  );
}
