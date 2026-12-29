// Выполнять вручную на своей странице «Моё время». Только чтение.
(async () => {
  const localDate = d => [d.getFullYear(), d.getMonth()+1, d.getDate()]
    .map(n => String(n).padStart(2, '0')).join('-');
  const now = new Date();
  const from = prompt('Начало сверки, ГГГГ-ММ-ДД', localDate(new Date(now.getFullYear(),now.getMonth(),1)));
  if (!from) return;
  const to = prompt('Конец сверки, ГГГГ-ММ-ДД', localDate(now));
  if (!to) return;
  const valid = s => /^\d{4}-\d\d-\d\d$/.test(s) && localDate(new Date(s+'T12:00:00')) === s;
  if (!valid(from) || !valid(to) || from > to) throw Error('Проверьте даты.');
  const raw = window.__NUXT__?.config?.public?.apiBase;
  if (!raw) throw Error('В конфигурации портала нет адреса API.');
  const url = new URL(raw, location.origin);
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) {
    throw Error('Нужен адрес API портала с HTTPS.');
  }
  if (!confirm(`Проверьте адрес API портала: ${url.origin}\nПрочитать свои задачи и табель за ${from} — ${to}?`)) return;
  const base = url.href.replace(/\/$/, '');
  const session = () => {
    try { return JSON.parse(localStorage.getItem('auth_session') || '{}')?.token; }
    catch { return null; }
  };
  const token = session();
  if (!token) throw Error('Войдите в портал и повторите.');
  let step = 0;
  async function get(path, params = {}) {
    const stage = ++step === 1 ? 'профиль' : step === 2 ? 'табель' : 'задачи';
    const tag = `[Табель ${step}/10 · ${stage}]`;
    const endpoint = new URL(base + path);
    endpoint.search = new URLSearchParams(params);
    let failure;
    for (let attempt = 1; attempt <= 2; attempt++) {
      if (token !== session()) throw Error('Сессия изменилась.');
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 30000);
      console.log(tag, 'Запрос', attempt);
      try {
        const response = await fetch(endpoint, {
          method: 'GET', redirect: 'error', cache: 'no-store', signal: controller.signal,
          headers: {Accept: 'application/json', Authorization: 'Bearer ' + token}
        });
        if (!response.ok) {
          failure = 'HTTP ' + response.status;
          if (![502,503,504].includes(response.status)) break;
        } else {
          const result = await response.json();
          if (token !== session()) throw Error('Сессия изменилась.');
          return result.data ?? result;
        }
      } catch (error) {
        if (token !== session()) throw Error('Сессия изменилась.');
        failure = controller.signal.aborted ? 'нет ответа за 30 секунд' : 'нет соединения или неверный ответ';
      } finally { clearTimeout(timeout); }
      if (attempt === 1) await new Promise(resolve => setTimeout(resolve, 1500));
    }
    throw Error(tag + ' ' + failure + '. Проверьте, открывается ли этот раздел в самом портале.');
  }
  const {user} = await get('/user');
  if (!user?.id) throw Error('Не удалось определить текущего пользователя.');
  const boundary = (day, time) => {
    const stamp = day + 'T' + time;
    const offset = -new Date(stamp).getTimezoneOffset();
    const pad = n => String(n).padStart(2, '0');
    return stamp + (offset < 0 ? '-' : '+') + pad(Math.floor(Math.abs(offset)/60)) + ':' + pad(Math.abs(offset)%60);
  };
  const sheet = await get('/service/hrm/timesheets/' + encodeURIComponent(user.id), {
    date_from: boundary(from, '00:00:00'), date_until: boundary(to, '23:59:59')
  });
  if (!sheet.time_spent || typeof sheet.time_spent !== 'object') throw Error('Неизвестный формат табеля.');
  // Не сохраняем ФИО, идентификатор сотрудника, причины отсутствия и комментарии.
  const time_spent = [];
  function walk(v, date, group) {
    if (Array.isArray(v)) return v.forEach(item => walk(item, date, group));
    if (!v || typeof v !== 'object') return;
    const parent = v.task || group;
    if ('attributes' in v) {
      const {time, event} = v.attributes;
      const day = v.date || date;
      if (event) {
        time_spent.push({date:day, attributes:{event:{from:event.from || day, until:event.until}}});
      } else if (time?.type === 'work' && Number.isSafeInteger(time.seconds_spent) && time.seconds_spent >= 0) {
        const task = v.attributes.task || parent;
        const id = task?.id ?? time.task_id ?? v.task_id;
        const project = v.attributes.project || task?.project;
        const ref = project?.identifier && task?.internal_id != null
          ? project.identifier + '-' + task.internal_id : null;
        const work = {type:'work', seconds_spent:time.seconds_spent};
        const ot = time.overtime ?? v.attributes.overtime ?? v.overtime;
        if (typeof ot === 'boolean') work.overtime = ot;
        const attributes = {time:work};
        if (Number.isSafeInteger(id) && id > 0) attributes.task = {id};
        else if (/^[A-Z][A-Z0-9]*-\d+$/.test(ref)) attributes.task = {ref};
        time_spent.push({date:day, attributes});
      } else if (time?.type !== 'pause') throw Error('Неизвестная запись времени.');
      return;
    }
    for (const [k, child] of Object.entries(v)) {
      if (k === 'task' || k === 'project') continue;
      walk(child, /^\d{4}-\d\d-\d\d/.test(k) ? k.slice(0,10) : v.date || date, parent);
    }
  }
  walk(sheet.time_spent);
  const byId = new Map();
  const views = {my_tasks:'мои задачи', im_worker:'помощник', im_viewer:'наблюдатель', im_assigner:'постановщик'};
  for (const [param, role] of Object.entries(views)) {
    for (const state of ['opened', 'closed']) {
      const tasks = await get('/service/project/tasks', {
        [param]:1, state, without_pagination:1, with_project:1
      });
      if (!Array.isArray(tasks)) throw Error('Неизвестная структура задач.');
      for (const t of tasks) {
        if (!Number.isSafeInteger(t.id)) throw Error('Не получен ID задачи.');
        const identifier = t.project?.identifier;
        if (!byId.has(t.id)) byId.set(t.id, {
          id:t.id, ref:identifier && t.internal_id != null ? identifier + '-' + t.internal_id : null,
          title:t.title, status:t.status?.name || t.status?.title || state,
          created_at:t.created_at, closed_at:t.closed_at, roles:[]
        });
        const roles = byId.get(t.id).roles;
        if (!roles.includes(role)) roles.push(role);
      }
    }
  }
  // Одноразовая привязка к профилю и серверу без сохранения логина и токена.
  const nonce = crypto.randomUUID();
  const bytes = new TextEncoder().encode(JSON.stringify([nonce,base,String(user.id)]));
  const proof = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),
    n => n.toString(16).padStart(2,'0')).join('');
  const dump = {tasks:[...byId.values()], period:{from,to}, time_spent, binding:{nonce,proof}};
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(dump)], {type:'application/json'}));
  link.download = 'tracker-tasks.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  console.log(`Выгружено задач — ${byId.size}, записей табеля — ${time_spent.length}. Сохраните файл в .local/.`);
})().catch(error => console.error('Выгрузка прервана.', error.message));
