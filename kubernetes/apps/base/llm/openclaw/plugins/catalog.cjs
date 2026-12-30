const fs = require('node:fs');
const JSON5 = require('node:module').createRequire('/app/package.json')('json5');

async function discover(provider) {
  const response = await fetch(provider.baseUrl + '/models', {
    headers: { Authorization: 'Bearer ' + process.env.LITELLM_API_KEY },
    redirect: 'error',
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return new Map((await response.json()).data.map(row => [row.id, row]));
}

async function configure(provider) {
  const rows = await discover(provider).catch(() => new Map());
  for (const model of provider.models) {
    // Pool maxima can come from different deployments. Keep their explicit limits.
    if (model.id.endsWith('-pool')) continue;
    const row = rows.get(model.id);
    const context = row?.max_input_tokens;
    const output = row?.max_output_tokens;
    if (!Number.isSafeInteger(context) || !Number.isSafeInteger(output) || output <= 0 || output >= context) {
      console.warn('Using fallback limits for', model.id);
      model.contextWindow = 131072;
      model.maxTokens = 8192;
      continue;
    }
    model.contextWindow = context;
    model.maxTokens = Math.min(model.maxTokens ?? output, output);
  }
}

async function main() {
  const config = JSON5.parse(fs.readFileSync('/tmp/openclaw.json', 'utf8'));
  await configure(config.models.providers.litellm);
  const dir = '/home/node/.openclaw';
  const temp = fs.mkdtempSync(dir + '/.catalog-');
  fs.writeFileSync(temp + '/config', JSON.stringify(config, null, 2), { mode: 0o600 });
  fs.renameSync(temp + '/config', dir + '/openclaw.json');
  fs.rmdirSync(temp);
}

if (require.main === module) main();
module.exports = { configure };
