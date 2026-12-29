// Шаблон для timesheet.py approved. Вставка показывает план. Запись только по отдельной команде.
(async () => {
  const plan = /* APPROVED_PLAN */ null;
  if (!plan?.checked || !plan.binding || !plan.rows?.length) throw Error('Сначала подготовьте выбранные строки.');
  window.importTime = undefined;
  const raw = window.__NUXT__?.config?.public?.apiBase;
  if (!raw) throw Error('Не найден API портала.');
  const url = new URL(raw, location.origin);
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash) {
    throw Error('Нужен адрес API портала по HTTPS.');
  }
  if (!confirm(`Проверьте адрес API ${url.origin}. Прочитать табель и проверить выбранные строки?`)) return;
  const base = url.href.replace(/\/$/, '');
  const session = () => {
    try { return JSON.parse(localStorage.getItem('auth_session') || '{}')?.token; }
    catch { return null; }
  };
  const token = session();
  const api = async (path, body) => {
    if (!token || token !== session()) throw Error('Проверьте сессию портала.');
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 30000);
    try {
      const response = await fetch(base + path, {
        method: body ? 'POST' : 'GET', redirect: 'error', cache: 'no-store', signal: controller.signal,
        headers: {Accept:'application/json', Authorization:'Bearer '+token,
          ...(body ? {'Content-Type':'application/json'} : {})},
        ...(body ? {body:JSON.stringify(body)} : {})
      });
      if (!response.ok || session() !== token) throw Error();
      const json = await response.json();
      if (session() !== token) throw Error();
      return json;
    } catch {
      throw Error(body ? 'Ответ о записи не подтверждён. Сверьте «Моё время» до повтора.' :
        'Не удалось проверить данные портала. Импорт остановлен.');
    } finally { clearTimeout(timeout); }
  };
  const profile = async () => {
    const result = await api('/user');
    const user = (result.data ?? result).user;
    const bytes = new TextEncoder().encode(JSON.stringify([plan.binding.nonce,base,String(user?.id)]));
    const proof = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
      n => n.toString(16).padStart(2,'0')).join('');
    if (!user?.id || proof !== plan.binding.proof) throw Error('Другой профиль или сервер. Повторите выгрузку.');
    return user.id;
  };
  const rows = plan.rows;
  const dates = rows.map(r => r.date).sort();
  const validDate = date => /^\d{4}-\d\d-\d\d$/.test(date) &&
    new Date(date+'T00:00:00Z').toISOString().slice(0,10) === date;
  const keys = new Set();
  for (const r of rows) {
    const key = [r.date,r.task_id,r.overtime].join('|');
    if (r.reason || !Number.isSafeInteger(r.task_id) || r.task_id <= 0 || keys.has(key) ||
        !validDate(r.date) || new Date(r.date+'T00:00:00') > new Date() ||
        typeof r.overtime !== 'boolean' || typeof r.comment !== 'string' || !r.comment.trim() ||
        Array.from(r.comment).length > 1000 || !Number.isSafeInteger(r.seconds_spent) ||
        r.seconds_spent <= 0 || r.seconds_spent > 86400 || r.seconds_spent % 1800) {
      throw Error('Недопустимая или повторная строка. Пересоберите отчёт.');
    }
    keys.add(key);
  }
  function boundary(day, time) {
    const stamp = day + 'T' + time, offset = -new Date(stamp).getTimezoneOffset();
    const pad = n => String(n).padStart(2,'0');
    return stamp + (offset < 0 ? '-' : '+') + pad(Math.floor(Math.abs(offset)/60)) + ':' + pad(Math.abs(offset)%60);
  }
  async function existing(id, userId) {
    const result = await api('/service/project/time-entries?task_id=' + id);
    if (!Array.isArray(result.data) || result.links?.next || result.meta?.last_page > 1 ||
        result.meta?.total > result.data.length) throw Error('Неполный список списаний. Проверьте задачу.');
    const mine = result.data.filter(x => x.user_id === userId && x.type !== 'pause');
    if (mine.some(x => !validDate(x.date?.slice(0,10)))) throw Error('Найдена запись без даты.');
    return mine;
  }
  async function preview() {
    const userId = await profile();
    const query = new URLSearchParams({
      date_from:boundary(dates[0], '00:00:00'), date_until:boundary(dates[dates.length-1], '23:59:59')
    });
    const sheet = await api('/service/hrm/timesheets/' + encodeURIComponent(userId) + '?' + query);
    const records = (sheet.data ?? sheet).time_spent;
    if (!records || typeof records !== 'object') throw Error('Табель недоступен.');
    const occupied = new Set();
    function walk(v, day) {
      if (Array.isArray(v)) return v.forEach(x => walk(x,day));
      if (!v || typeof v !== 'object') throw Error('Неверный формат табеля.');
      if (v.attributes) {
        const {event,time} = v.attributes;
        if (time?.type === 'pause') return;
        if (!event && !time) throw Error('Неизвестная запись табеля.');
        const from = (event?.from || v.date || day)?.slice(0,10);
        const to = (event?.until || from)?.slice(0,10);
        if (!validDate(from) || !validDate(to) || from > to) throw Error('Запись без корректной даты.');
        for (const d of dates) if (d >= from && d <= to) occupied.add(d);
      } else if ('entries' in v) {
        walk(v.entries,day);
      } else {
        for (const [k, child] of Object.entries(v)) {
          if (!validDate(k.slice(0,10))) throw Error('Неизвестная группировка табеля.');
          walk(child,k.slice(0,10));
        }
      }
    }
    walk(records);
    const tasks = new Map();
    for (const id of new Set(rows.map(r => r.task_id))) {
      const task = (await api('/service/project/tasks/' + id)).data;
      if (task?.id !== id) throw Error('Не удалось подтвердить задачу.');
      tasks.set(id,task);
      for (const old of await existing(id,userId)) occupied.add(old.date.slice(0,10));
    }
    const ready = rows.filter(r => {
      const task = tasks.get(r.task_id);
      const ref = task.project?.identifier + '-' + task.internal_id;
      return !occupied.has(r.date) && !task.deleted_at && (r.ref === 'id:'+task.id || r.ref === ref) &&
        (!task.created_at || r.date >= task.created_at.slice(0,10)) &&
        (!task.closed_at || r.date <= task.closed_at.slice(0,10));
    });
    return {ready,userId};
  }
  const {ready} = await preview();
  console.table(rows.map(r => ({номер:r.number, дата:r.date, задача:r.ref, часы:r.seconds_spent/3600,
    сверхурочно:r.overtime, комментарий:r.comment, статус:ready.includes(r) ? 'к записи' : 'пропуск'})));
  if (!ready.length) return console.log('Нет строк для записи. Ничего не отправлено.');
  let used = false;
  const submit = async () => {
    if (used || window.importTime !== submit) throw Error('Выполните предварительную сверку заново.');
    used = true;
    window.importTime = undefined;
    if (!confirm(`Создать в «Моём времени» только строки № ${ready.map(r=>r.number).join(', ')}? Всего ${ready.reduce((n,r)=>n+r.seconds_spent,0)/3600} ч.`)) return;
    const {ready:current,userId} = await preview();
    if (ready.some(r => !current.includes(r))) throw Error('Табель изменился. Проверьте строки ещё раз.');
    for (const r of ready) {
      const body = {task_id:r.task_id,user_id:userId,type:'work',date:r.date,
        seconds_spent:r.seconds_spent,overtime:r.overtime,comment:r.comment};
      const created = await api('/service/project/time-entries',body);
      const id = created?.data?.id;
      const verified = id && (await existing(r.task_id,userId)).some(x =>
        String(x.id) === String(id) && x.date.slice(0,10) === r.date && x.overtime === r.overtime &&
        x.seconds_spent === r.seconds_spent && x.comment === r.comment);
      if (!verified) throw Error('Запись не подтверждена. Импорт остановлен. Проверьте «Моё время».');
      console.log('Подтверждена строка №', r.number);
    }
    console.log('Подтверждено записей —',ready.length);
  };
  window.importTime = submit;
  console.log('Ничего не отправлено. После проверки таблицы для записи выполните await importTime()');
})().catch(error => console.error('Импорт остановлен.',error.message));
