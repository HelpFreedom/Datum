/**
 * Окно переживает гибель процесса отрисовки (так его убивает нехватка памяти —
 * SIGKILL, им сценарий и убивает): перезагружается само, а терминал подключается к ТОМУ ЖЕ opencode — с прежним
 * экраном и живым вводом. Проект — от того же сервера.
 *
 * opencode — поддельный (DATUM_OPENCODE=scripts/ui/fake-opencode.sh): проверяется
 * труба, а не агент. Код 1 — если что-то не пережило падения.
 */
const sleep = (t) => new Promise((r) => setTimeout(r, t));

module.exports = async function run({ win, app }) {
  // Мёртвая страница на запрос не отвечает вовсе: без предела сценарий
  // висел бы, а не проваливался.
  const js = (c) => Promise.race([win.webContents.executeJavaScript(c), sleep(5000).then(() => null)]);
  // Не ответила — пустой экран: проверка скажет «ПРОВАЛ», а не упадёт на null.
  const screen = async () => (await js(`(document.querySelector('.xterm-rows') || {}).innerText || ''`)) ?? '';
  const type = async (text) => {
    for (const ch of text) {
      win.webContents.sendInputEvent({ type: 'keyDown', keyCode: ch });
      win.webContents.sendInputEvent({ type: 'char', keyCode: ch });
      win.webContents.sendInputEvent({ type: 'keyUp', keyCode: ch });
      await sleep(40);
    }
    win.webContents.sendInputEvent({ type: 'keyDown', keyCode: 'Return' });
    win.webContents.sendInputEvent({ type: 'char', keyCode: 'Return' });
    win.webContents.sendInputEvent({ type: 'keyUp', keyCode: 'Return' });
    await sleep(600);
  };
  const results = [];
  const check = (name, ok, detail = '') => {
    results.push(ok);
    console.log(`   ${ok ? 'ОК  ' : 'ПРОВАЛ'} ${name.padEnd(36)} ${detail}`);
  };

  await sleep(8000);
  await js(`[...document.querySelectorAll('button')].find(b => b.innerText.includes('Запустить OpenCode')).click()`);
  await sleep(2500);
  await js(`document.querySelector('.xterm-helper-textarea')?.focus()`);
  await type('abc');
  const before = await screen();
  check('терминал до падения', before.includes('до падения') && before.includes('эхо: abc'));
  const parts = await js(`document.querySelectorAll('.part .name').length`);

  // Убиваем SIGKILL — так процесс отрисовки убивает нехватка памяти, ради
  // которой восстановление и сделано. `forcefullyCrashRenderer` для этого не
  // годится: он роняет процесс аварийно (FATAL «Crashing because hung»), и
  // systemd-coredump ~45 с пишет его дамп — всё это время мёртвый процесс
  // числится живым, `render-process-gone` не приходит, а в системе после
  // каждого прогона оставался дамп. Замерено: с ним окно поднималось через
  // 52 с, с SIGKILL — через 0.6 с.
  const old = win.webContents.getOSProcessId();
  process.kill(old, 'SIGKILL');
  // Ждём не вслепую, а новую страницу: другой процесс и ответ на вопрос.
  let reloaded = false;
  for (let i = 0; i < 60 && !reloaded; i++) {
    await sleep(500);
    const now = win.webContents.getOSProcessId();
    reloaded = now !== 0 && now !== old && (await js(`document.readyState`)) === 'complete';
  }
  check('окно перезагрузилось само', reloaded);
  await sleep(4000);                                   // подключение терминала и проекта

  const after = await screen();
  check('экран терминала после падения', after.includes('до падения') && after.includes('эхо: abc'));
  await js(`document.querySelector('.xterm-helper-textarea')?.focus()`);
  await type('xyz');
  check('ввод идёт тому же opencode', (await screen()).includes('эхо: xyz'));
  const partsAfter = await js(`document.querySelectorAll('.part .name').length`);
  check('проект на месте', partsAfter === parts && parts > 0, `${partsAfter} дет.`);

  const ok = results.every(Boolean);
  console.log(ok ? 'Окно переживает падение отрисовки.' : 'Падение отрисовки не пережито.');
  app.exit(ok ? 0 : 1);
};
