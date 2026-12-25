/**
 * Поле воздуха в живом окне: агент зовёт `airflow` (через сервер — так, как
 * его зовёт MCP), окно получает наложение «воздух: поле» событием новой
 * геометрии и рисует его цветом в вершинах; `datum show --isolate` прячет
 * корпус, чтобы сечения было видно.
 *
 * Проверяется: операция ответила полем (`ok`), окно знает наложение как
 * деталь (по `.datum/window.json` — оно выделено при показе), и в нём есть
 * цвет — не серая деталь: в снимке хватает «тёплых» и «холодных» пикселей.
 * Расчёт идёт минуты (шаг 2 мм), поэтому сценарий долгий.
 *
 * Снимки: -1 (наложение рядом с корпусом), -2 (только наложение).
 *
 *   DATUM_SCENARIO=scripts/ui/airflow.cjs DATUM_OUT=/tmp/airflow.png npm start -- <копия examples/enclosure>
 */
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const sleep = (t) => new Promise((r) => setTimeout(r, t));

const OVERLAY = 'воздух: поле';

module.exports = async function run({ win, app }) {
  const out = process.env.DATUM_OUT || '/tmp/airflow.png';
  const project = process.argv.find((a) => fs.existsSync(path.join(a, 'datum.toml')));
  const root = path.resolve(__dirname, '..', '..');
  const js = (code) => win.webContents.executeJavaScript(code);
  const fail = (why) => {
    console.error('ПРОВАЛ: ' + why);
    return app.exit(1);
  };
  const shot = async (suffix) => {
    const file = out.replace(/\.png$/, '') + suffix + '.png';
    const image = await win.webContents.capturePage();
    fs.writeFileSync(file, image.toPNG());
    console.log(`  снимок: ${file}`);
    return image;
  };
  // Цветные пиксели поля: красный заметно сильнее синего — тёплые, наоборот —
  // холодные. Серая деталь и фон не дают ни тех, ни других.
  const colours = (image) => {
    const { width, height } = image.getSize();
    const px = image.toBitmap();                    // BGRA
    let warm = 0;
    let cold = 0;
    for (let i = 0; i < width * height * 4; i += 4) {
      const b = px[i];
      const r = px[i + 2];
      if (r - b > 80) warm++;
      else if (b - r > 80) cold++;
    }
    return { warm, cold, total: width * height };
  };
  if (!project) return fail('проект не передан');
  await sleep(Number(process.env.DATUM_WAIT_MS ?? 9000));

  const started = Date.now();
  const answer = await js(`(async () => {
    const ep = await window.datum.endpoint();
    const r = await fetch('/api/ops/airflow', {
      method: 'POST',
      headers: { 'X-Datum-Token': ep.token, 'X-Datum-Client': '1', 'X-Datum-Actor': 'agent',
                 'Content-Type': 'application/json' },
      body: JSON.stringify({ project: ${JSON.stringify(project)}, enclosure: 'case:case',
                             max_minutes: 10 }),
    });
    const body = await r.json();
    const res = body.result ?? {};
    return { status: r.status, error: res.error ?? null, ok: res.ok ?? null,
             state: res.status ?? null, t_air_max: res.t_air_max ?? null,
             glb: res.glb?.url ?? null };
  })()`);
  console.log(`  airflow (${Math.round((Date.now() - started) / 1000)} с):`, JSON.stringify(answer));
  if (answer.status !== 200 || answer.error) return fail('airflow отказал: ' + JSON.stringify(answer));
  if (!answer.ok || !answer.glb) return fail('поля нет: ' + JSON.stringify(answer));

  await sleep(4000);                                   // событие дошло, GLB загрузился
  await shot('-1');

  try {
    execFileSync(path.join(root, '.venv', 'bin', 'python'),
      ['-m', 'datum.cli', 'show', project, '--parts', OVERLAY, '--isolate',
       '--note', 'поле воздуха'],
      { cwd: path.join(root, 'py'), encoding: 'utf-8', timeout: 60000 });
  } catch (e) {
    return fail('datum show отказал: ' + (e.stderr || e.message));
  }
  await sleep(3000);
  const seen = JSON.parse(fs.readFileSync(path.join(project, '.datum', 'window.json'), 'utf-8'));
  console.log('  окно:', JSON.stringify({ selected: seen.selected ?? null, hidden: seen.hidden ?? [] }));
  const image = await shot('-2');
  if (seen.selected !== OVERLAY) return fail('окно не знает наложения «' + OVERLAY + '»');
  const c = colours(image);
  console.log(`  цвет: тёплых ${c.warm}, холодных ${c.cold} из ${c.total}`);
  if (c.warm < 200 || c.cold < 200) return fail('наложение без цвета поля');
  console.log('Поле воздуха видно в окне.');
};
