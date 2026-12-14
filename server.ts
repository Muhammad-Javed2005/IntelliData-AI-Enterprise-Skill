import express from 'express';
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT_DIR = path.resolve(__dirname);
const SKILL_DIR = path.resolve(ROOT_DIR, 'IntelliData-AI-Skill');
const ZIP_PATH = path.resolve(ROOT_DIR, 'IntelliData-AI-Enterprise-Skill.zip');

function resolvePythonBin(): string {
  const venvPy = '/tmp/skill-venv/bin/python3';
  if (fs.existsSync(venvPy)) {
    return venvPy;
  }
  return 'python3';
}

const SYNTHETIC_DATASETS: Record<string, { name: string; filename: string; description: string; csv: string }> = {
  enterprise_sales: {
    name: 'Enterprise B2B Sales (Synthetic)',
    filename: 'enterprise_sales.csv',
    description: '12 synthetic B2B order records across regions, product tiers, and months with intentional duplicates and missing discount values.',
    csv: [
      'order_id,order_date,region,product_tier,units,unit_price,revenue,customer_email',
      'ORD-1001,2026-01-08,North America,Enterprise,12,450,5400,ops@acme-corp.example',
      'ORD-1002,2026-01-19,Europe,Growth,8,220,1760,billing@nordic.example',
      'ORD-1003,2026-02-04,North America,Enterprise,15,450,6750,finance@apex.example',
      'ORD-1004,2026-02-17,APAC,Starter,20,95,1900,admin@pacific.example',
      'ORD-1005,2026-03-03,Europe,Enterprise,10,450,4500,it@berlin-tech.example',
      'ORD-1006,2026-03-18,North America,Growth,18,220,3960,procurement@summit.example',
      'ORD-1007,2026-04-06,APAC,Enterprise,22,450,9900,data@tokyo-labs.example',
      'ORD-1008,2026-04-21,Europe,Growth,9,220,1980,accounts@paris-cloud.example',
      'ORD-1009,2026-05-09,North America,Enterprise,25,450,11250,vp@horizon.example',
      'ORD-1010,2026-05-22,LATAM,Starter,14,95,1330,team@andes.example',
      'ORD-1011,2026-06-05,North America,Enterprise,30,450,13500,cfo@vertex.example',
      'ORD-1011,2026-06-05,North America,Enterprise,30,450,13500,cfo@vertex.example',
    ].join('\n'),
  },
  support_sla: {
    name: 'Operations SLA & Tickets (Synthetic)',
    filename: 'support_sla.csv',
    description: '10 synthetic ticket resolution records with response latency outlier and category distribution.',
    csv: [
      'ticket_id,created_date,department,priority,resolution_hours,csat_score',
      'TK-201,2026-01-11,Platform,High,4.2,4.8',
      'TK-202,2026-01-24,Billing,Medium,8.5,4.3',
      'TK-203,2026-02-08,Security,Critical,1.9,4.9',
      'TK-204,2026-02-19,Platform,Low,14.0,4.0',
      'TK-205,2026-03-07,Integrations,High,6.1,4.6',
      'TK-206,2026-03-25,Billing,Medium,9.2,4.2',
      'TK-207,2026-04-12,Platform,Critical,2.3,4.9',
      'TK-208,2026-04-29,Integrations,High,96.0,2.1',
      'TK-209,2026-05-14,Security,Medium,5.4,4.7',
      'TK-209,2026-05-14,Security,Medium,5.4,4.7',
    ].join('\n'),
  },
};

function collectSkillFiles(dir: string, base: string = dir): { path: string; size: number }[] {
  const results: { path: string; size: number }[] = [];
  if (!fs.existsSync(dir)) return results;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (['__pycache__', '.pytest_cache', '.git', 'node_modules', '.venv'].includes(entry.name)) {
      continue;
    }
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectSkillFiles(full, base));
    } else if (entry.isFile() && !entry.name.endsWith('.pyc')) {
      results.push({
        path: path.relative(base, full).split(path.sep).join('/'),
        size: fs.statSync(full).size,
      });
    }
  }
  return results.sort((a, b) => a.path.localeCompare(b.path));
}

async function runSkillScript(scriptName: string, args: string[], cwd: string): Promise<string> {
  const scriptPath = path.resolve(SKILL_DIR, 'scripts', scriptName);
  if (!scriptPath.startsWith(path.resolve(SKILL_DIR, 'scripts') + path.sep)) {
    throw new Error('Invalid script path');
  }
  const py = resolvePythonBin();
  const { stdout } = await execFileAsync(py, [scriptPath, ...args], {
    cwd,
    timeout: 15000,
    maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
  });
  return stdout;
}

async function withSyntheticWorkspace<T>(
  datasetId: string,
  fn: (workDir: string, filePath: string) => Promise<T>,
): Promise<T> {
  const ds = SYNTHETIC_DATASETS[datasetId];
  if (!ds) {
    throw new Error('Unknown synthetic dataset ID.');
  }
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'intellidata-ui-'));
  try {
    const filePath = path.join(tempDir, ds.filename);
    fs.writeFileSync(filePath, ds.csv, 'utf8');
    return await fn(tempDir, filePath);
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
}

async function createApp() {
  const app = express();
  app.use(express.json({ limit: '256kb' }));

  app.get('/api/skill/overview', (_req, res) => {
    const files = collectSkillFiles(SKILL_DIR);
    const zipExists = fs.existsSync(ZIP_PATH);
    const zipBytes = zipExists ? fs.statSync(ZIP_PATH).size : 0;
    res.json({
      skillName: 'IntelliData AI – Enterprise Data Analytics Skill',
      zipFilename: 'IntelliData-AI-Enterprise-Skill.zip',
      zipAvailable: zipExists,
      zipBytes,
      fileCount: files.length,
      files,
      datasets: Object.entries(SYNTHETIC_DATASETS).map(([id, d]) => ({
        id,
        name: d.name,
        filename: d.filename,
        description: d.description,
      })),
    });
  });

  app.get('/api/skill/file', (req, res) => {
    const rel = typeof req.query.path === 'string' ? req.query.path : '';
    if (!rel || rel.includes('\0')) {
      res.status(400).json({ error: 'Invalid file path parameter.' });
      return;
    }
    const resolved = path.resolve(SKILL_DIR, rel);
    if (!resolved.startsWith(SKILL_DIR + path.sep) || !fs.existsSync(resolved) || !fs.statSync(resolved).isFile()) {
      res.status(404).json({ error: 'Skill file not found.' });
      return;
    }
    res.json({
      path: path.relative(SKILL_DIR, resolved).split(path.sep).join('/'),
      content: fs.readFileSync(resolved, 'utf8'),
    });
  });

  app.get('/api/skill/download', (_req, res) => {
    if (!fs.existsSync(ZIP_PATH)) {
      res.status(404).json({ error: 'Packaged ZIP archive not found.' });
      return;
    }
    res.download(ZIP_PATH, 'IntelliData-AI-Enterprise-Skill.zip');
  });

  app.post('/api/demo/inspect', async (req, res) => {
    const datasetId = typeof req.body?.datasetId === 'string' ? req.body.datasetId : 'enterprise_sales';
    try {
      const output = await withSyntheticWorkspace(datasetId, async (workDir, filePath) => {
        const raw = await runSkillScript('inspect_data.py', ['--file', filePath, '--root', workDir], workDir);
        return JSON.parse(raw);
      });
      res.json(output);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Inspection failed';
      res.status(400).json({ error: msg });
    }
  });

  app.post('/api/demo/analyze', async (req, res) => {
    const datasetId = typeof req.body?.datasetId === 'string' ? req.body.datasetId : 'enterprise_sales';
    try {
      const result = await withSyntheticWorkspace(datasetId, async (workDir, filePath) => {
        const analysisRaw = await runSkillScript('analyze_data.py', ['--file', filePath, '--root', workDir], workDir);
        const chartRaw = await runSkillScript('visualize_data.py', ['--file', filePath, '--chart', 'auto', '--root', workDir], workDir);
        return {
          analysis: JSON.parse(analysisRaw),
          chart: JSON.parse(chartRaw),
        };
      });
      res.json(result);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Analysis failed';
      res.status(400).json({ error: msg });
    }
  });

  app.post('/api/demo/sql', async (req, res) => {
    const datasetId = typeof req.body?.datasetId === 'string' ? req.body.datasetId : 'enterprise_sales';
    const query = typeof req.body?.query === 'string' ? req.body.query.trim() : '';
    if (!query || query.length > 2000) {
      res.status(400).json({ error: 'Provide a SQL query up to 2000 characters.' });
      return;
    }
    try {
      const output = await withSyntheticWorkspace(datasetId, async (workDir, filePath) => {
        const raw = await runSkillScript(
          'sql_engine.py',
          ['--file', `data=${filePath}`, '--query', query, '--root', workDir],
          workDir,
        );
        return JSON.parse(raw);
      });
      res.json(output);
    } catch (err: unknown) {
      const e = err as { stdout?: string; message?: string };
      if (e.stdout) {
        try {
          res.status(400).json(JSON.parse(e.stdout));
          return;
        } catch {
          // ignore
        }
      }
      res.status(400).json({ error: e.message || 'SQL execution failed.' });
    }
  });

  app.post('/api/demo/report', async (req, res) => {
    const datasetId = typeof req.body?.datasetId === 'string' ? req.body.datasetId : 'enterprise_sales';
    try {
      const htmlContent = await withSyntheticWorkspace(datasetId, async (workDir, filePath) => {
        const outHtml = path.join(workDir, 'intellidata_outputs', 'report.html');
        await runSkillScript(
          'generate_report.py',
          ['--file', filePath, '--format', 'html', '--output', outHtml, '--root', workDir],
          workDir,
        );
        return fs.readFileSync(outHtml, 'utf8');
      });
      res.json({ html: htmlContent });
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Report generation failed';
      res.status(400).json({ error: msg });
    }
  });

  app.post('/api/skill/run-tests', async (_req, res) => {
    try {
      const py = resolvePythonBin();
      const { stdout } = await execFileAsync(
        py,
        ['-m', 'pytest', '-v', '-p', 'no:cacheprovider', 'tests'],
        {
          cwd: SKILL_DIR,
          timeout: 30000,
          maxBuffer: 2 * 1024 * 1024,
          env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' },
        },
      );
      res.json({ passed: true, output: stdout });
    } catch (err: unknown) {
      const e = err as { stdout?: string; stderr?: string; message?: string };
      res.status(500).json({ passed: false, output: e.stdout || e.stderr || e.message || 'Test run failed' });
    }
  });

  if (process.env.NODE_ENV === 'production') {
    const distDir = path.resolve(ROOT_DIR, 'dist');
    app.use(express.static(distDir));
    app.get('*', (_req, res) => {
      res.sendFile(path.join(distDir, 'index.html'));
    });
  } else {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  }

  app.listen(3000, '0.0.0.0', () => {
    console.log('IntelliData AI Skill Studio listening on http://localhost:3000');
  });
}

createApp();
