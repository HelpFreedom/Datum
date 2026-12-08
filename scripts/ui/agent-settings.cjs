/** Настройка запуска, запуск OpenCode и agy, восстановление терминала и смена проекта. */
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { setTimeout: sleep } = require('node:timers/promises');

async function until(check, reason) {
  for (let i = 0; i < 120; i++) {
    if (await check()) return;
    await sleep(250);
  }
  assert.fail(reason);
}

module.exports = async function run({ win }) {
  const wc = win.webContents;
  const js = (code) => wc.executeJavaScript(code);
  const status = () => js('window.datum?.agent.status()');
  const screenHas = (text) => js(`document.querySelector('.xterm-rows')?.innerText.includes(${JSON.stringify(text)})`);
  const click = (selector) => js(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const fill = (selector, value) => js(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set.call(el, ${JSON.stringify(value)});
    el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
  })()`);
  const openSettings = async () => {
    await click('button[aria-label="Настройки агента"]');
    await until(() => js('document.querySelector(".agent-settings select:enabled") !== null'), 'настройки открылись');
  };
  const save = () => click('.agent-settings button[type="submit"]');
  const dialogClosed = () => js('document.querySelector(".agent-settings") === null');
  const launch = () => click('.agent-intro button.primary');

  await until(() => js('document.querySelector(".part .name") !== null'), 'детали проекта загрузились');
  assert.deepEqual(await status(), { running: false, kind: null });
  await openSettings();
  await fill('.agent-settings select:first-of-type', 'agy');
  await fill('.agent-settings label:nth-child(2) select', 'custom');
  await fill('.agent-settings input', 'http://localhost');
  await save();
  await until(() => js('document.querySelector(".agent-settings [role=alert]")?.textContent.includes("порт")'),
    'адрес без порта отклонён');
  await fill('.agent-settings input', 'http://127.0.0.1:1');
  await save();
  await until(dialogClosed, 'настройки сохранились');
  assert.deepEqual(await js('window.datum.agent.settings()'), { kind: 'agy', proxy: 'http://127.0.0.1:1' });
  assert.match(await js('document.querySelector(".agent-intro button").textContent'), /Antigravity/);

  await launch();
  await until(() => screenHas('поддельный agy'), 'agy запустился');
  await js('window.datum.agent.write("show\\n")');
  await until(() => screenHas('эхо: show'), 'ввод дошёл до agy');

  // Новые настройки применяются к следующему CLI, текущий переживает reload.
  await openSettings();
  await fill('.agent-settings select:first-of-type', 'opencode');
  await fill('.agent-settings label:nth-child(2) select', 'direct');
  await save();
  await until(dialogClosed, 'настройки второго запуска сохранились');
  const loaded = once(wc, 'did-finish-load', { signal: AbortSignal.timeout(15000) });
  wc.reload();
  await loaded;
  await until(() => screenHas('поддельный agy'), 'терминал восстановился с прежним выводом');
  assert.deepEqual(await status(), { running: true, kind: 'agy' });
  await js('window.datum.agent.write("after-reload\\n")');
  await until(() => screenHas('эхо: after-reload'), 'прежний agy принимает ввод');

  const before = wc.getURL();
  void js(`(async () => {
    const current = (await window.datum.projects.list()).find((entry) => entry.current);
    await window.datum.projects.copy(current.id, 'Второй агент');
  })()`).catch(() => undefined);
  await until(() => wc.getURL() !== before, 'окно переключилось на другой проект');
  await until(async () => (await status())?.running === false, 'старый агент остановился');
  await until(() => js('document.querySelector(".agent-intro button")?.textContent.includes("OpenCode")'),
    'сохранился следующий агент по умолчанию');
  assert.deepEqual(await js('window.datum.agent.settings()'), { kind: 'opencode', proxy: '' });
  await launch();
  await until(() => screenHas('поддельный opencode'), 'OpenCode запустился после agy');
  console.log('ОК: настройки агента, запуск OpenCode и agy, перезагрузка окна и смена проекта.');
};
