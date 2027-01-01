#!/usr/bin/env node
import { spawn, execFileSync } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT_DIR = path.resolve(__dirname, "..");
const PY_DIR = path.join(ROOT_DIR, "services", "knowledge-engine");
const GO_DIR = path.join(ROOT_DIR, "services", "gateway-sync");
const WEB_DIR = path.join(ROOT_DIR, "apps", "web");
const SCREENSHOTS_DIR = path.join(ROOT_DIR, "reports", "screenshots");

const requireFromWeb = createRequire(path.join(WEB_DIR, "package.json"));
const { chromium } = requireFromWeb("playwright-core");

const CHROME_EXECUTABLE =
  process.env.CHROME_EXECUTABLE ||
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      srv.close(() => resolve(addr.port));
    });
    srv.on("error", reject);
  });
}

function waitForStdoutPrefix(proc, prefix, timeoutMs = 30000) {
  return new Promise((resolve, reject) => {
    let buffer = "";
    let stderrBuf = "";
    const timer = setTimeout(() => {
      reject(new Error(`Timed out waiting for "${prefix}". stderr=${stderrBuf}`));
    }, timeoutMs);

    proc.stdout.on("data", (chunk) => {
      buffer += chunk.toString("utf-8");
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        const idx = line.indexOf(prefix);
        if (idx !== -1) {
          clearTimeout(timer);
          resolve(line.slice(idx + prefix.length).trim());
          return;
        }
      }
    });
    proc.stderr.on("data", (chunk) => {
      stderrBuf += chunk.toString("utf-8");
    });
    proc.on("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`Process exited early (code=${code}) while waiting for "${prefix}": ${stderrBuf}`));
    });
  });
}

async function waitForHttpOk(url, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url);
      if (res.ok) return;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`Timed out waiting for HTTP 200 from ${url}`);
}

function assert(cond, msg) {
  if (!cond) {
    throw new Error(`ASSERTION FAILED: ${msg}`);
  }
}

async function main() {
  assert(
    fs.existsSync(CHROME_EXECUTABLE),
    `Google Chrome executable not found at ${CHROME_EXECUTABLE}`,
  );
  fs.mkdirSync(SCREENSHOTS_DIR, { recursive: true });

  const pyExe = fs.existsSync(path.join(PY_DIR, ".venv", "bin", "python"))
    ? path.join(PY_DIR, ".venv", "bin", "python")
    : "python3";

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "know-ai-web-e2e-"));
  const goBin = path.join(tmpDir, "gateway");
  console.log("[WEB-E2E] Building Go gateway-sync binary...");
  execFileSync("go", ["build", "-o", goBin, "./cmd/gateway"], {
    cwd: GO_DIR,
    stdio: "inherit",
  });

  let pyProc = null;
  let goProc = null;
  let viteProc = null;
  let browser = null;

  try {
    // 1. Start Python Knowledge Engine
    pyProc = spawn(
      pyExe,
      [
        "-m",
        "know_ai.server",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--reference-time",
        "2026-06-01T00:00:00Z",
      ],
      {
        cwd: PY_DIR,
        env: { ...process.env, PYTHONPATH: PY_DIR },
        stdio: ["ignore", "pipe", "pipe"],
      },
    );
    const engineUrl = await waitForStdoutPrefix(pyProc, "KNOW_AI_ENGINE_READY ");
    console.log(`[WEB-E2E] Python Knowledge Engine ready at ${engineUrl}`);

    // Register corpus_v1 ontology terms for full multi-hop alias support
    const ontologyRaw = JSON.parse(
      fs.readFileSync(path.join(ROOT_DIR, "data", "corpus_v1", "ontology.json"), "utf-8"),
    );
    const ontRes = await fetch(`${engineUrl}/internal/ontology`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tenant_id: "acme-corp",
        terms: ontologyRaw.terms || [],
      }),
    });
    assert(ontRes.ok, `Failed to register ontology: HTTP ${ontRes.status}`);

    // 2. Start Go Gateway pointing to Python Engine
    goProc = spawn(goBin, [], {
      cwd: GO_DIR,
      env: {
        ...process.env,
        GATEWAY_ADDR: "127.0.0.1:0",
        ENGINE_BASE_URL: engineUrl,
        ENGINE_TIMEOUT_MS: "10000",
        AUTH_MODE: "dev-header",
        ENABLE_DEV_SAMPLES: "true",
      },
      stdio: ["ignore", "pipe", "pipe"],
    });
    const gatewayUrl = await waitForStdoutPrefix(goProc, "KNOW_AI_GATEWAY_READY ");
    console.log(`[WEB-E2E] Go Gateway ready at ${gatewayUrl}`);

    // 3. Start Vite preview server proxying /v1 and /healthz to Go Gateway
    const webPort = await getFreePort();
    const webUrl = `http://127.0.0.1:${webPort}`;
    viteProc = spawn(
      "pnpm",
      ["exec", "vite", "preview", "--host", "127.0.0.1", "--port", String(webPort), "--strictPort"],
      {
        cwd: WEB_DIR,
        env: { ...process.env, VITE_GATEWAY_URL: gatewayUrl },
        stdio: ["ignore", "pipe", "pipe"],
      },
    );
    await waitForHttpOk(webUrl, 20000);
    console.log(`[WEB-E2E] Web Console preview server ready at ${webUrl}`);

    // 4. Launch real Google Chrome via playwright-core
    browser = await chromium.launch({
      executablePath: CHROME_EXECUTABLE,
      headless: true,
      args: ["--no-sandbox", "--disable-gpu"],
    });
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
    const page = await context.newPage();

    const consoleErrors = [];
    const pageErrors = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });
    page.on("pageerror", (err) => {
      pageErrors.push(String(err));
    });

    await page.goto(webUrl, { waitUntil: "networkidle" });
    await page.waitForSelector('[data-testid="header-backend-badges"]');

    // View 2: Sync & Reconcile Console (ingest -> dedup -> double reconcile)
    await page.click('[data-testid="tab-sync"]');
    await page.waitForSelector('[data-testid="btn-ingest-10"]:not([disabled])');
    await page.click('[data-testid="btn-ingest-10"]');
    await page.waitForFunction(() =>
      document.querySelector('[data-testid="sync-log-card"]')?.textContent?.includes('"applied": 10'),
    );
    await page.click('[data-testid="btn-repeat-ingest"]');
    await page.waitForFunction(() =>
      document.querySelector('[data-testid="sync-log-card"]')?.textContent?.includes('"dedup_skipped": 10'),
    );
    await page.click('[data-testid="btn-double-reconcile"]');
    await page.waitForFunction(() => {
      const txt = document.querySelector('[data-testid="sync-log-card"]')?.textContent || "";
      return txt.includes('"pass2"') && txt.includes('"events_emitted": 0') && txt.includes('"writes_applied": 0');
    });
    const syncShot = path.join(SCREENSHOTS_DIR, "02_sync_reconcile.png");
    await page.screenshot({ path: syncShot, fullPage: true });
    console.log("[WEB-E2E] View 2 (Sync & Reconcile Console) passed: ingest, repeat-dedup, and double-reconcile verified.");

    // View 1: Retrieval & Grounding Workbench (V2 Policy, Conflict, Unauthorized ACL, Unanswerable)
    await page.click('[data-testid="tab-workbench"]');
    await page.click('[data-testid="preset-v2-policy"]');
    await page.waitForSelector('[data-testid="grounded-badge"]');
    const v2Text = await page.textContent('[data-testid="query-result-card"]');
    assert(v2Text?.includes("pol-data-retention-v2"), "V2 Policy citation missing");
    assert(v2Text?.includes("365 days"), "V2 Policy fact '365 days' missing");
    await page.waitForSelector('[data-testid="latency-breakdown-card"]');
    const wbShot = path.join(SCREENSHOTS_DIR, "01_workbench_v2_policy.png");
    await page.screenshot({ path: wbShot, fullPage: true });
    console.log("[WEB-E2E] View 1 (V2 Policy query + citation + latency breakdown) passed.");

    // Conflict Pair preset
    await page.click('[data-testid="preset-conflict"]');
    await page.waitForSelector('[data-testid="conflict-warning-banner"]');
    console.log("[WEB-E2E] View 1 (Conflict Pair warning banner) passed.");

    // Unauthorized ACL preset -> Abstention badge + 0 leak
    await page.click('[data-testid="preset-unauth-acl"]');
    await page.waitForSelector('[data-testid="abstention-badge"]');
    const aclAnswer = await page.textContent('[data-testid="answer-text"]');
    assert(!aclAnswer?.includes("145M"), "ACL leak detected in UI answer!");
    const absShot = path.join(SCREENSHOTS_DIR, "01b_workbench_abstention.png");
    await page.screenshot({ path: absShot, fullPage: true });

    // Unanswerable preset -> unsupported_identifier abstention
    await page.click('[data-testid="preset-unanswerable"]');
    await page.waitForFunction(() =>
      document.querySelector('[data-testid="abstention-badge"]')?.textContent?.includes("unsupported_identifier"),
    );
    console.log("[WEB-E2E] View 1 (Unauthorized ACL + Unanswerable abstention) passed.");

    // View 3: Compiler & Ontology Graph Explorer
    await page.click('[data-testid="tab-compiler"]');
    await page.waitForSelector('[data-testid="ontology-graph-svg"]');
    await page.waitForFunction(
      () => document.querySelectorAll('[data-testid="graph-node"]').length >= 5,
    );
    const nodeCount = await page.locator('[data-testid="graph-node"]').count();
    const edgeCount = await page.locator('[data-testid="ontology-graph-svg"] line').count();
    assert(nodeCount >= 5 && edgeCount >= 5, `Expected >=5 graph nodes & edges, got nodes=${nodeCount} edges=${edgeCount}`);
    await page.locator('[data-testid="graph-node"]').first().click();
    const graphShot = path.join(SCREENSHOTS_DIR, "03_compiler_ontology_graph.png");
    await page.screenshot({ path: graphShot, fullPage: true });
    console.log(`[WEB-E2E] View 3 (Compiler & Ontology Graph) passed: nodes=${nodeCount}, edges=${edgeCount}.`);

    // View 4: Golden Dataset Ablation Dashboard (B0..B4 for dev_regression and blind_holdout)
    await page.click('[data-testid="tab-ablation"]');
    const expectedRows = [
      "B0_vector_only",
      "B1_hybrid_bm25_vector",
      "B2_hybrid_bm25_vector_graph",
      "B3_full_veknow_deterministic",
      "B4_full_veknow_neural_cross_encoder",
    ];
    for (const rowId of expectedRows) {
      await page.waitForSelector(`[data-testid="ablation-row-${rowId}"]`);
    }
    const devShot = path.join(SCREENSHOTS_DIR, "04_ablation_dev.png");
    await page.screenshot({ path: devShot, fullPage: true });

    await page.click('[data-testid="split-blind_holdout"]');
    await page.waitForFunction(() =>
      document.querySelector('[data-testid="view-ablation"]')?.textContent?.includes("split: blind_holdout"),
    );
    for (const rowId of expectedRows) {
      await page.waitForSelector(`[data-testid="ablation-row-${rowId}"]`);
    }
    const holdShot = path.join(SCREENSHOTS_DIR, "04b_ablation_holdout.png");
    await page.screenshot({ path: holdShot, fullPage: true });
    console.log("[WEB-E2E] View 4 (Golden Dataset Ablation B0..B4 on dev_regression & blind_holdout) passed.");

    // Verify zero console/page errors & non-empty screenshots
    assert(consoleErrors.length === 0, `Console errors detected: ${consoleErrors.join(" | ")}`);
    assert(pageErrors.length === 0, `Uncaught page errors detected: ${pageErrors.join(" | ")}`);

    for (const shot of [wbShot, absShot, syncShot, graphShot, devShot, holdShot]) {
      const stat = fs.statSync(shot);
      assert(stat.size > 10000, `Screenshot ${shot} is unexpectedly small (${stat.size} bytes)`);
      console.log(`[WEB-E2E] Screenshot verified: ${path.relative(ROOT_DIR, shot)} (${stat.size} bytes)`);
    }

    console.log("[WEB-E2E] ALL REAL-BROWSER E2E CHECKS PASSED WITH 0 CONSOLE/PAGE ERRORS!");
  } finally {
    if (browser) await browser.close().catch(() => {});
    for (const proc of [viteProc, goProc, pyProc]) {
      if (proc && !proc.killed) {
        proc.kill("SIGTERM");
      }
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error("[WEB-E2E] FAILED:", err);
  process.exit(1);
});
