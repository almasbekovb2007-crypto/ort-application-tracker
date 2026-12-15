import assert from 'node:assert/strict';
import {readFileSync, writeFileSync} from 'node:fs';
import https from 'node:https';
import {performance} from 'node:perf_hooks';
import {setTimeout as sleep} from 'node:timers/promises';
import vm from 'node:vm';
import {gunzipSync} from 'node:zlib';

const [portText, fixtureFile, caFile, reportFile] = process.argv.slice(2);
const port = Number(portText);
assert.ok(Number.isInteger(port) && port >= 1024 && port <= 65535, 'Pass the isolated local HTTPS port');
const origin = `https://localhost:${port}`;
const fixture = JSON.parse(readFileSync(fixtureFile, 'utf8').replace(/^\uFEFF/, ''));
assert.equal(fixture.accounts, 100_000);
assert.equal(fixture.students.length, 500);
assert.equal(new Set(fixture.students.map(student => student.session)).size, 500);

const sandbox = {window: {}};
vm.runInNewContext(readFileSync(new URL('../frontend/domain.js', import.meta.url), 'utf8'), sandbox);
const {search} = sandbox.window.ORT;
const agent = new https.Agent({keepAlive: true, maxSockets: 550, maxFreeSockets: 500, ca: readFileSync(caFile)});

const limits = {page: 3000, bootstrap: 3000, search: 2000, filter: 2000, application: 3000};
const samples = Object.fromEntries(Object.keys(limits).map(name => [name, []]));
const errors = [];
const statusCounts = {};
let errorCount = 0;
let active = 0;
let peak = 0;
let fullSince = 0;
let firstDeparture = 0;
let inflight = 0;
let peakInflight = 0;
let applications = 0;
const started = new Set();
const rampMs = 16_000;
const holdMs = 65_000;

function request(path, options = {}) {
  const start = performance.now();
  const headers = {'Host': `localhost:${port}`, 'Accept-Encoding': 'gzip', ...options.headers};
  if (options.body) {
    headers['Content-Type'] = 'application/json';
    headers['Content-Length'] = Buffer.byteLength(options.body);
  }
  inflight++;
  peakInflight = Math.max(peakInflight, inflight);
  const result = new Promise((resolve, reject) => {
    const req = https.request({hostname: '127.0.0.1', servername: 'localhost', port, path, headers, agent,
      method: options.body ? 'POST' : 'GET', timeout: 12_000}, res => {
      const chunks = [];
      res.on('data', chunk => chunks.push(chunk));
      res.once('error', reject);
      res.once('end', () => resolve({code: res.statusCode, headers: res.headers, elapsed: performance.now() - start,
        body: Buffer.concat(chunks)}));
    });
    req.once('timeout', () => req.destroy(new Error('HTTP timeout')));
    req.once('error', reject);
    req.end(options.body);
  });
  return result.finally(() => { inflight--; });
}

function json(response) {
  const bytes = response.headers['content-encoding'] === 'gzip' ? gunzipSync(response.body) : response.body;
  return JSON.parse(bytes.toString('utf8'));
}

async function get(path, options, status, metric) {
  const response = await request(path, options);
  statusCounts[response.code] = (statusCounts[response.code] || 0) + 1;
  if (response.code !== status) throw new Error(`${path}: HTTP ${response.code}, expected ${status}`);
  if (metric) samples[metric].push(response.elapsed);
  return response;
}

function timedSearch(data, options, metric) {
  const start = performance.now();
  const found = search(data, options);
  samples[metric].push(performance.now() - start);
  assert.ok(found.length, 'The test search must produce results');
}

function record(error) {
  errorCount++;
  if (errors.length < 12) errors.push(error.message);
}

function distribution(values, limit) {
  values.sort((a, b) => a - b);
  const percentile = p => Math.round((values[Math.max(0, Math.ceil(p * values.length) - 1)] || 0) * 100) / 100;
  return {samples: values.length, p50Ms: percentile(.5), p95Ms: percentile(.95), p99Ms: percentile(.99),
    maxMs: percentile(1), aboveLimit: values.filter(value => value > limit).length, limitMs: limit};
}

try {
  const health = json(await get('/api/v1/health/', {}, 200));
  assert.equal(health.status, 'ok');
  assert.equal(health.payments_enabled, false, 'Do not run the write workload with Stripe enabled');
  const adminHeaders = {Cookie: 'sessionid=' + fixture.adminSession};
  const adminBootstrap = await get('/api/v1/bootstrap/', {headers: adminHeaders}, 200, 'bootstrap');
  const admin = json(adminBootstrap);
  assert.equal(admin.session.role, 'admin');
  assert.equal(admin.data.userCount, fixture.accounts);
  const directory = json(await get('/api/v1/admin/users/?page=4000', {headers: adminHeaders}, 200, 'bootstrap'));
  assert.equal(directory.total, fixture.accounts);
  assert.equal(directory.page, 4000);
  assert.equal(directory.users.length, 25);
  assert.equal(admin.data.users.length, 1);
  const searched = json(await get('/api/v1/admin/users/?q=student-099958%40load.invalid', {headers: adminHeaders}, 200, 'bootstrap'));
  assert.equal(searched.total, 1);
  assert.equal(searched.users[0].email, 'student-099958@load.invalid');

  const beginning = performance.now();
  const endAt = beginning + rampMs + holdMs;
  const steadyAt = beginning + rampMs;
  const users = fixture.students.map(async (student, index) => {
    await sleep(Math.max(0, beginning + index * rampMs / (fixture.students.length - 1) - performance.now()));
    active++;
    peak = Math.max(active, peak);
    if (active === fixture.students.length) fullSince = performance.now();
    const headers = {Cookie: 'sessionid=' + student.session};
    let submitted = false;
    const applyAt = steadyAt + (index % 500) * 75;
    try {
      const navigationStarted = performance.now();
      const page = await get('/', {headers}, 200);
      const html = page.headers['content-encoding'] === 'gzip' ? gunzipSync(page.body) : page.body;
      const assets = [...html.toString('utf8').matchAll(/(?:src|href)="((?:styles\.css|preferences\.js|domain\.js|app\.js)[^"]*)"/g)];
      assert.equal(assets.length, 4);
      await Promise.all(assets.map(([, path]) => get('/' + path, {headers}, 200)));
      const csrf = await get('/api/v1/auth/csrf/', {headers}, 200);
      const csrfToken = json(csrf).csrfToken;
      const csrfCookie = csrf.headers['set-cookie'].find(cookie => cookie.startsWith('csrftoken=')).split(';')[0];
      let catalog = json(await get('/api/v1/bootstrap/', {headers}, 200, 'bootstrap'));
      assert.equal(catalog.session.role, 'student');
      samples.page.push(performance.now() - navigationStarted);
      started.add(index);
      while (performance.now() < endAt) {
        try {
          timedSearch(catalog.data, {query: 'математика'}, 'search');
          timedSearch(catalog.data, {city: 'Бишкек', format: 'online', maxPrice: 5000, freeSeats: true}, 'filter');
          if (!submitted && performance.now() >= applyAt) {
            submitted = true;
            const submissionStarted = performance.now();
            const response = await get('/api/v1/applications/', {
              headers: {...headers, Cookie: headers.Cookie + '; ' + csrfCookie, Origin: origin, 'X-CSRFToken': csrfToken},
              body: JSON.stringify({cohort_id: student.cohort, name: 'Нагрузочная заявка', phone: '+996555000000', comment: ''}),
            }, 201);
            const id = json(response).id;
            catalog = json(await get('/api/v1/bootstrap/', {headers}, 200, 'bootstrap'));
            assert.ok(catalog.data.applications.some(application => application.id === id && application.status === 'pending'));
            samples.application.push(performance.now() - submissionStarted);
            applications++;
          }
        } catch (error) { record(error); }
        await sleep(Math.max(0, Math.min(4600 + (index * 173 % 4300), endAt - performance.now())));
      }
    } catch (error) { record(error); }
    finally {
      if (active === fixture.students.length) firstDeparture = performance.now();
      active--;
    }
  });
  await Promise.all(users);

  const stats = Object.fromEntries(Object.entries(samples).map(([metric, values]) => [metric, distribution(values, limits[metric])]));
  const concurrentSeconds = fullSince && firstDeparture ? Math.floor((firstDeparture - fullSince) / 1000) : 0;
  const elapsedSeconds = (performance.now() - beginning) / 1000;
  if (elapsedSeconds > (rampMs + holdMs) / 1000 + 15) {
    record(new Error('The scenario exceeded its time window, for example because the host was suspended'));
  }
  const report = {
    generatedAt: new Date().toISOString(), accounts: fixture.accounts, centers: fixture.centers, courses: fixture.courses,
    cohorts: fixture.cohorts, trials: fixture.trials, concurrentUsers: peak, activeTogetherSeconds: concurrentSeconds,
    startedUsers: started.size, peakInflight, applications, errorCount, statusCounts, stats, errors,
  };
  report.passed = peak === 500 && started.size === 500 && concurrentSeconds >= 60 && applications === 500
    && errorCount === 0 && Object.values(stats).every(value => value.samples > 0 && value.aboveLimit === 0);
  const output = JSON.stringify(report, null, 2);
  writeFileSync(reportFile, output + '\n');
  console.log(output);
  if (!report.passed) process.exitCode = 1;
} finally { agent.destroy(); }
