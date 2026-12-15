/* Багыт: live Django/PostgreSQL frontend. */
(() => {
  'use strict';
  // BAGYT_LIVE_CLIENT: all authoritative records come from Django/PostgreSQL.
  const $ = selector => document.querySelector(selector);
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const money = value => new Intl.NumberFormat(window.BagytPreferences?.locale || 'ru-RU').format(value) + ' сом';
  const date = (value, options = {}) => new Intl.DateTimeFormat(window.BagytPreferences?.locale || 'ru-RU', { day: 'numeric', month: 'long', timeZone: 'Asia/Bishkek', ...options }).format(new Date(value.length === 10 ? value + 'T12:00:00+06:00' : value));
  let legacyFavorites = [];
  try { legacyFavorites = JSON.parse(localStorage.getItem('bagyt-favorites') || '[]'); } catch {}
  let legacyFavoritesMigrated = false;
  let db = { centers: [], courses: [], teachers: [], users: [], applications: [], trials: [], trialRegistrations: [], reviews: [], categories: [], logs: [], favorites: [], favoriteCenters: [], notifications: [] };
  let session = null, storageAvailable = true, compare = [], selectedCohort = null, toastTimer, emailCodeTimer = null, afterLogin = null, authRole = 'student';
  let current = { path: '/', params: new URLSearchParams() };
  let refreshTicket = 0;
  let paymentRefreshTimer = null;
  let trialClock = null;
  let trialResultTimer = null;
  const generalTrialSections = [
    ['math', 'Математика'], ['analogy', 'Аналогии'],
    ['reading', 'Чтение и понимание'], ['grammar', 'Грамматика'],
  ];
  let serverClockOffset = 0;
  let hasServerClock = false;
  const serverNow = () => hasServerClock ? performance.now() + serverClockOffset : Date.now();
  const trialEnd = trial => trial.endsAt ? Date.parse(trial.endsAt) : Date.parse(trial.date) + trial.duration * 60000;
  function syncServerClock(value) {
    const serverTime = Date.parse(value);
    if (!Number.isFinite(serverTime)) return;
    serverClockOffset = serverTime - performance.now();
    hasServerClock = true;
  }
  async function api(route, method = 'GET', body) {
    const headers = { Accept: 'application/json' };
    const multipart = body instanceof FormData;
    if (body !== undefined && !multipart) headers['Content-Type'] = 'application/json';
    const token = document.cookie.split('; ').find(c => c.startsWith('csrftoken='))?.split('=')[1];
    if (token) headers['X-CSRFToken'] = decodeURIComponent(token);
    let response;
    try { response = await fetch('/api/v1/' + route, {method, headers, credentials: 'same-origin',
      body: body === undefined || multipart ? body : JSON.stringify(body)}); }
    catch { throw new Error('Нет связи с сервером. Проверьте соединение и повторите действие.'); }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = multipart && Array.isArray(data.error?.fields) ? data.error.fields.join(' ') : '';
      throw new Error(detail || data.error?.message || data.detail || 'Не удалось выполнить запрос. Обновите страницу.');
    }
    return data;
  }
  async function refresh() {
    const ticket = ++refreshTicket;
    let value = await api('bootstrap/');
    if (ticket !== refreshTicket) return;
    db = value.data; session = value.session; syncServerClock(value.serverTime);
    if (!legacyFavoritesMigrated && session?.role === 'student' && legacyFavorites.length) {
      legacyFavoritesMigrated = true;
      for (const id of legacyFavorites) {
        try { await api('favorites/', 'POST', { kind: 'course', id: Number(id), saved: true }); } catch {}
      }
      localStorage.removeItem('bagyt-favorites');
      legacyFavorites = [];
      value = await api('bootstrap/');
      if (ticket !== refreshTicket) return;
      db = value.data; session = value.session; syncServerClock(value.serverTime);
    }
    render();
    const counter = $('#notification-count');
    if (counter) counter.textContent = session ? db.notifications.filter(n => !n.read).length || '' : '';
    schedulePaymentRefresh();
  }
  function schedulePaymentRefresh(initial = true) {
    clearTimeout(paymentRefreshTimer);
    paymentRefreshTimer = null;
    const onTests = current.path === '/dashboard/student/tests';
    const onApplications = current.path === '/dashboard/student/applications';
    if ((!onTests && !onApplications) || session?.role !== 'student') return;
    const pendingTrials = onTests ? db.trialRegistrations.filter(r => r.userId === session.userId && r.status === 'pending_payment') : [];
    const pendingApplications = onApplications ? db.applications.filter(a => a.userId === session.userId && a.payment === 'payment-pending') : [];
    if (!pendingTrials.length && !pendingApplications.length) return;
    const delay = initial && (current.params.has('trialPayment') || current.params.get('payment') === 'done') ? 0 : 5000;
    const page = location.hash;
    const userId = session.userId;
    paymentRefreshTimer = setTimeout(async () => {
      let changed = false;
      for (const registration of pendingTrials) {
        try {
          const result = await api(`trial-registrations/${registration.id}/payment-status/`, 'POST', {});
          if (result.status !== registration.status) {
            changed = true;
            toast(result.status === 'registered' ? 'Оплата подтверждена. Вы записаны на тест.' : 'Срок оплаты истёк. Место освобождено.');
          }
        } catch {}
      }
      for (const application of pendingApplications) {
        try {
          const result = await api(`applications/${application.id}/payment-status/`, 'POST', {});
          if (result.status !== application.payment || Number(result.paid) !== Number(application.paidAmount)) {
            changed = true;
            toast(Number(result.paid) > Number(application.paidAmount) ? 'Оплата подтверждена.' : 'Статус оплаты обновлён.');
          }
        } catch {}
      }
      if (location.hash !== page || session?.userId !== userId) return;
      if (changed) await refresh().catch(error => { toast(error.message); schedulePaymentRefresh(false); });
      else schedulePaymentRefresh(false);
    }, delay);
  }
  async function payForTrial(id) {
    const result = await api(`trial-registrations/${id}/checkout/`, 'POST', {});
    if (result.status === 'registered') {
      await refresh();
      toast('Оплата подтверждена. Вы записаны на тест.');
      return;
    }
    if (!/^https:\/\/checkout\.stripe\.com\//.test(result.url || '')) {
      throw new Error('Не удалось открыть оплату Stripe.');
    }
    location.assign(result.url);
  }
  function passwordForm() {
    return `<form id="password-form" class="panel"><h2>Изменить пароль</h2><div class="form-grid"><label>Текущий пароль<input name="old_password" type="password" autocomplete="current-password" required></label><label>Новый пароль<input name="new_password" type="password" autocomplete="new-password" required minlength="10" maxlength="128"></label></div><p class="filter-caption">Не менее 10 символов. Избегайте простых паролей и повторения адреса почты.</p><div class="form-error" role="alert"></div><button class="btn btn-green" type="submit">Сохранить пароль</button></form>`;
  }
  function notificationsPage() {
    const unread = db.notifications.some(n => !n.read);
    return dashTitle('Уведомления', 'Все важные сообщения также отправляются на вашу электронную почту.', unread ? button('notifications-read-all', 'Прочитать все', '', 'btn-green') : '') + `<section class="panel">${db.notifications.length ? db.notifications.map(n => `<article class="application-row"><div>${n.read ? '' : '<span class="badge">Новое</span>'}<h3>${escape(n.title)}</h3><p>${escape(n.message)}</p>${n.link ? `<a class="text-link" href="#${escape(n.link)}">Открыть курс и поток ↗</a>` : ''}<br><small class="muted">${date(n.date,{hour:'2-digit',minute:'2-digit'})}</small></div>${n.read ? '' : button('notification-read','Прочитано',`data-id="${n.id}"`)}</article>`).join('') : '<p class="muted">Уведомлений пока нет.</p>'}</section>`;
  }

  const user = () => session && db.users.find(u => u.id === session.userId);
  const center = id => db.centers.find(c => c.id === Number(id));
  const course = id => db.courses.find(c => c.id === Number(id));
  const roleName = role => ({ student: 'Абитуриент', center: 'Учебный центр', admin: 'Администратор' }[role] || 'Гость');
  const statuses = { pending: 'На рассмотрении', pending_payment: 'Ожидает оплаты', accepted: 'Принята', rejected: 'Отклонена', cancelled: 'Отменена', approved: 'Опубликовано', closed: 'Набор закрыт', open: 'Набор открыт', registered: 'Вы записаны', attended: 'Тест пройден', missed: 'Тест пропущен', held: 'Демо-взнос подтверждён', 'not-required': 'Без оплаты', unpaid: 'Не оплачено', 'booking-unpaid': 'Ожидает оплаты брони', 'booking-paid': 'Бронь оплачена', 'balance-due': 'Нужно оплатить остаток', paid: 'Оплачено полностью', 'payment-pending': 'Онлайн-оплата обрабатывается', 'payment-failed': 'Оплата не прошла' };
  const badge = (status, text) => `<span class="badge ${escape(status)}">${escape(text || statuses[status] || status)}</span>`;
  const button = (action, text, extra = '', style = 'btn-outline') => `<button class="btn btn-small ${style}" data-action="${action}" ${extra}>${text}</button>`;
  const breadcrumbs = title => `<div class="breadcrumbs"><a href="#/">Главная</a><span>/</span><span>${escape(title)}</span></div>`;
  const empty = (title, text, href = '#/catalog', label = 'Найти курс') => `<div class="empty-state"><span aria-hidden="true">↗</span><h3>${title}</h3><p>${text}</p><a class="btn btn-green" href="${href}">${label} ↗</a></div>`;
  function toast(message) {
    const element = $('#toast'); element.textContent = message; element.classList.add('visible');
    clearTimeout(toastTimer); toastTimer = setTimeout(() => element.classList.remove('visible'), 5000);
  }
  function clearEmailCodeTimer() {
    if (emailCodeTimer !== null) clearInterval(emailCodeTimer);
    emailCodeTimer = null;
  }
  function startEmailCodeTimer() {
    const countdown = $('.code-countdown');
    if (!countdown) return;
    const expiresAt = Date.now() + 10 * 60 * 1000;
    const update = () => {
      const remaining = Math.max(0, Math.ceil((expiresAt - Date.now()) / 1000));
      if (!remaining) {
        countdown.textContent = 'Срок действия кода истёк. Запросите новый код.';
        clearEmailCodeTimer();
        return;
      }
      countdown.textContent = `Код действует ещё ${String(Math.floor(remaining / 60)).padStart(2, '0')}:${String(remaining % 60).padStart(2, '0')}`;
    };
    update();
    emailCodeTimer = setInterval(update, 1000);
  }
  function openModal(html, wide = false) {
    clearEmailCodeTimer();
    const modal = $('#modal'); modal.classList.toggle('wide', wide); $('#modal-content').innerHTML = html;
    if (!modal.open) modal.showModal();
    modal.scrollTop = 0;
  }
  function closeModal() { $('#modal').close(); }
  function dashboardHome(role) {
    return '/dashboard/' + role + (role === 'student' ? '/profile' : '/overview');
  }
  function updateHeader() {
    $('.notification-link').hidden = !session;
    const student = session?.role === 'student';
    const centerWorkspace = session?.role === 'center';
    const admin = session?.role === 'admin';
    document.body.classList.toggle('student-session', student);
    document.body.classList.toggle('center-session', centerWorkspace);
    document.body.classList.toggle('admin-session', admin);
    const profileLink = $('.account-profile-link');
    const profileLabel = admin ? 'Кабинет администратора' : 'Профиль';
    profileLink.hidden = !student && !admin;
    profileLink.setAttribute('aria-label', profileLabel);
    profileLink.title = profileLabel;
    $('.student-mobile-menu').hidden = !student;
    const workspaceMenu = $('.workspace-mobile-menu');
    const dashboardRoute = current.path.match(/^\/dashboard\/(admin|center)(?:\/([^/]+))?$/);
    const activeTab = dashboardRoute && dashboardRoute[1] === session?.role ? dashboardRoute[2] || 'overview' : '';
    workspaceMenu.hidden = !admin && !centerWorkspace;
    workspaceMenu.innerHTML = workspaceMenu.hidden ? '' : dashboardMenu(session.role, activeTab);
    $('#navigation').setAttribute('aria-label', admin ? 'Кабинет администратора' : 'Основная навигация');
    $('.center-workspace-link').hidden = !centerWorkspace;
    $('.header-inner').classList.toggle('is-authenticated', Boolean(session));
    $('#account-button').hidden = Boolean(session);
    let modeSwitcher = $('#admin-mode-switcher');
    if (session?.canSwitchRole) {
      if (!modeSwitcher) {
        modeSwitcher = document.createElement('select'); modeSwitcher.id = 'admin-mode-switcher'; modeSwitcher.className = 'role-switcher';
        modeSwitcher.setAttribute('aria-label', 'Переключить режим кабинета');
        modeSwitcher.innerHTML = '<option value="admin">Администратор</option><option value="center">Учебный центр</option><option value="student">Абитуриент</option>';
        modeSwitcher.addEventListener('change', async () => {
          const role = modeSwitcher.value; modeSwitcher.disabled = true;
          try {
            await api('admin/switch-role/', 'POST', { role });
            session.role = role; await refresh(); navigate(dashboardHome(role));
            toast('Открыт режим: ' + roleName(role));
          } catch (error) { toast(error.message); modeSwitcher.value = session.role; }
          finally { modeSwitcher.disabled = false; }
        });
        $('.header-actions').append(modeSwitcher);
      }
      modeSwitcher.value = session.role; modeSwitcher.hidden = false;
    } else if (modeSwitcher) modeSwitcher.hidden = true;
    document.querySelectorAll('[data-nav]').forEach(link => link.classList.toggle('active', current.path.startsWith('/' + link.dataset.nav) || (link.dataset.nav === 'centers' && current.path.startsWith('/center/'))));
    const bar = $('#compare-bar'); bar.hidden = !compare.length;
    bar.innerHTML = `<span>К сравнению: <b>${compare.length} из 3</b></span>${button('compare', 'Сравнить ↗', '', 'btn-lime') }<button data-action="clear-compare">Очистить</button>`;
  }
  function navigate(path) {
    if (location.hash === '#' + path) { closeModal(); render(); } else location.hash = path;
  }
  function queryURL(values) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(values)) if (value) params.set(key, value);
    return '#/catalog' + (params.size ? '?' + params.toString() : '');
  }
  function optionList(values, currentValue = '', placeholder = 'Все') {
    return `<option value="">${placeholder}</option>` + values.map(v => {
      const [value, label] = Array.isArray(v) ? v : [v, v];
      return `<option value="${escape(value)}" ${String(value) === String(currentValue) ? 'selected' : ''}>${escape(label)}</option>`;
    }).join('');
  }
  function displayCohort(item) {
    const f = Object.fromEntries(current.params);
    return ORT.matchingCohorts(item, f)[0] || item.cohorts.find(c => c.status === 'open') || item.cohorts[0];
  }
  function ratingLabel(item) {
    const r = { score: item.rating, count: item.reviews };
    return r.count ? `<span class="star" aria-hidden="true">★</span> <b>${r.score.toFixed(1)}</b> <span>· отзывов: ${r.count}</span>` : '<span>Пока нет оценок</span>';
  }
  function courseCard(item) {
    const c = displayCohort(item), organization = center(item.centerId), saved = db.favorites.includes(item.id);
    return `<article class="course-card">
      <div class="card-art ${escape(item.color)}"><span class="card-badge">${ORT.price(c) < c.price ? '−' + c.discount + '% на раннюю запись' : escape(item.category)}</span><button class="icon-btn ${saved ? 'saved' : ''}" data-action="favorite" data-id="${item.id}" aria-label="${saved ? 'Убрать из избранного' : 'В избранное'}: ${escape(item.title)}" aria-pressed="${saved}">${saved ? '♥' : '♡'}</button><span class="card-symbol" aria-hidden="true">${escape(item.symbol)}</span><span class="decor" aria-hidden="true">✧</span></div>
      <div class="card-body"><a class="center-line" href="#/center/${organization.id}"><span class="center-mini">${escape(organization.mark)}</span>${escape(organization.name)}<span class="verified" aria-label="Центр подтверждён">✦</span><span>· ${escape(organization.city)}</span></a>
      <h3><a href="#/course/${item.id}?cohort=${c.id}">${escape(item.title)}</a></h3><div class="rating">${ratingLabel(item)}</div>
      <div class="card-meta"><span>${ORT.formats[c.format]}</span><span>${escape(c.language)}</span><span>${escape(item.tags[0])}</span></div>
      <div class="card-details"><span>◷ Старт ${date(c.start)}</span><span class="seat-dot">● ${ORT.available(c)} мест</span></div>
      <div class="card-bottom"><div class="price">${money(ORT.price(c))}<small>за весь курс · ${date(c.start)} — ${date(c.end)}</small></div><a class="btn btn-soft btn-small" href="#/course/${item.id}?cohort=${c.id}">Подробнее ↗</a></div>
      <label class="card-compare"><input type="checkbox" data-compare="${item.id}" ${compare.includes(item.id) ? 'checked' : ''}> Добавить к сравнению</label></div></article>`;
  }
  function home() {
    const popular = ORT.search(db).slice(0, 3);
    return `<div class="container"><section class="hero" aria-labelledby="hero-title"><div class="hero-copy"><span class="pill"><span class="tiny-dot"></span> ТВОЙ СЛЕДУЮЩИЙ ШАГ — ПОСТУПЛЕНИЕ</span><h1 id="hero-title">Большие планы.<br>Твой курс.<br><em>Твой результат.</em></h1><p>Найди подготовку к ОРТ, которая подходит именно тебе. Сравни курсы и начни свой путь к поступлению.</p><div class="hero-actions"><a href="#/catalog" class="btn btn-green">Подобрать курс <span aria-hidden="true">↗</span></a><a href="#/trials" class="text-link">Попробовать свои силы <span aria-hidden="true">→</span></a></div><div class="hero-footnote"><span aria-hidden="true">✓</span><span>Все условия, расписание и места — в одном месте</span></div></div>
      <div class="hero-art" role="img" aria-label="Иллюстрация цели: 200 баллов на ОРТ и пошаговая подготовка"><div class="art-orbit"></div><span class="art-star" aria-hidden="true">✳</span><div class="score-card"><div class="score-head"><span class="eyebrow">ТВОЯ ЦЕЛЬ БЛИЖЕ, ЧЕМ КАЖЕТСЯ</span><span>↗</span></div><div class="score-ring"><div><b>200<span style="font-size:25px">+</span></b><small>твоя цель на ОРТ</small></div></div><p>Шаг за шагом к поступлению</p><div class="progress-dots"><i></i><i></i><i></i><i></i><i></i></div></div><div class="float-card float-math" aria-hidden="true">x² + y²</div><div class="float-card float-success"><b>✓</b><div><strong>Первый шаг сделан!</strong>Дальше — только вперёд</div></div><div class="float-card float-note" aria-hidden="true">Всё получится.<br>Начни сегодня ↗</div><span class="art-star second" aria-hidden="true">✧</span><span class="art-caption">ТВОЙ ПУТЬ НАЧИНАЕТСЯ ЗДЕСЬ</span></div></section>
      <form class="search-panel" id="hero-search" role="search"><label>ЧТО ХОЧЕШЬ ПОДТЯНУТЬ?<input name="query" placeholder="Предмет, курс или учебный центр" aria-label="Поиск курсов"></label><label>ГОРОД<select name="city" aria-label="Город">${optionList(['Бишкек', 'Ош', 'Каракол'], '', 'Любой город')}</select></label><label>ФОРМАТ<select name="format" aria-label="Формат обучения">${optionList(Object.entries(ORT.formats), '', 'Любой формат')}</select></label><button class="btn btn-green" type="submit">Найти курс <span aria-hidden="true">↗</span></button></form><div class="quick-topics">С чего начать: <button data-action="subject" data-subject="Комплексная подготовка">Основной тест</button><button data-action="subject" data-subject="Математика">Математика</button><button data-action="subject" data-subject="Английский язык">Английский язык</button></div>
      <section class="section home-popular"><div class="section-header"><div><span class="eyebrow">ВЫБИРАЙ СВОЁ НАПРАВЛЕНИЕ</span><h2>От первого шага до «я поступил»</h2><p>Программы для твоих целей, темпа и расписания.</p></div><a class="text-link" href="#/catalog">Все курсы <span>↗</span></a></div><div class="subject-tabs" aria-label="Направления"><a class="chip active" href="#/catalog">Все направления</a><a class="chip" href="${queryURL({ subject: 'Комплексная подготовка' })}">✳ Основной тест</a><a class="chip" href="${queryURL({ subject: 'Математика' })}">x² Математика</a><a class="chip" href="${queryURL({ subject: 'Английский язык' })}">Aa Английский</a><a class="chip" href="${queryURL({ subject: 'Химия' })}">H₂ Химия</a></div><div class="course-grid">${popular.map(courseCard).join('')}</div><div class="journey-strip"><span class="strip-icon" aria-hidden="true">◎</span><div><h3>Пока не знаешь свой уровень?</h3><p>Пробный ОРТ поможет понять, с чего начать подготовку.</p></div><a href="#/trials" class="text-link">Найти пробный тест ↗</a></div></section></div>
      <section class="steps-section"><div class="container"><div class="section-header"><div><span class="eyebrow">ПРОЩЕ, ЧЕМ КАЖЕТСЯ</span><h2>Три шага к твоему курсу</h2></div></div><div class="steps-grid"><div><span class="step-num">01</span><span class="step-arrow" aria-hidden="true">⟶</span><h3>Найди своё направление</h3><p>Выбери предмет, город и формат. Оставь только то, что подходит тебе.</p></div><div><span class="step-num">02</span><span class="step-arrow" aria-hidden="true">⟶</span><h3>Сравни и выбери</h3><p>Посмотри программу, преподавателя, стоимость и расписание потоков.</p></div><div><span class="step-num">03</span><h3>Сделай первый шаг</h3><p>Оставь заявку на удобный поток и следи за её статусом в кабинете.</p></div></div></div></section><div class="container section"><div class="cta-panel"><div><span class="eyebrow">БУДУЩЕЕ НАЧИНАЕТСЯ СЕЙЧАС</span><h2>Твой курс уже где-то здесь.</h2><p>Осталось найти тот самый — и начать.</p></div><span aria-hidden="true">✳</span><a href="#/catalog" class="btn btn-lime">Найти свой курс ↗</a></div></div>`;
  }
  function catalog() {
    const f = Object.fromEntries(current.params), items = ORT.search(db, f);
    const heading = f.favorites ? 'Твоё избранное' : f.center ? 'Курсы центра «' + (center(f.center)?.name || '') + '»' : 'Найди свой курс';
    return `<div class="container"><div class="page-head">${breadcrumbs('Каталог курсов')}<span class="eyebrow">ПОДГОТОВКА К ОРТ</span><h1>${escape(heading)}<span style="color:var(--green)">.</span></h1><p>Твои цели, твой темп, твой выбор. Всё остальное мы собрали здесь.</p></div><button class="btn btn-outline mobile-filters" data-action="filters" aria-expanded="false" aria-controls="filters-panel">☷ Фильтры и поиск</button><div class="catalog-layout"><aside class="filter-panel" id="filters-panel" aria-label="Фильтры курсов"><div class="filter-head"><h3>Фильтры</h3><button data-action="reset-filters">Сбросить</button></div><form id="filters-form">${f.favorites ? '<input type="hidden" name="favorites" value="1">' : ''}${f.center ? `<input type="hidden" name="center" value="${escape(f.center)}">` : ''}<input type="hidden" name="query" value="${escape(f.query || '')}"><label>Город<select name="city">${optionList(['Бишкек', 'Ош', 'Каракол'], f.city, 'Все города')}</select></label><label>Направление<select name="subject">${optionList(db.categories, f.subject, 'Все направления')}</select></label><label>Формат обучения<select name="format">${optionList(Object.entries(ORT.formats), f.format, 'Любой формат')}</select></label><label>Язык обучения<select name="language">${optionList(['Русский', 'Кыргызский'], f.language, 'Любой язык')}</select></label><label>Цена за весь курс, до<input type="number" name="maxPrice" min="0" max="1000000" step="100" placeholder="Например, 15 000" value="${escape(f.maxPrice || '')}"></label><label class="check-label"><input type="checkbox" name="discount" value="1" ${f.discount ? 'checked' : ''}> Только со скидкой</label><label class="check-label"><input type="checkbox" name="freeSeats" value="1" ${f.freeSeats ? 'checked' : ''}> Есть свободные места</label><button class="btn btn-green btn-wide" type="submit" id="filter-submit">${showLabel(items.length)}</button></form><p class="filter-caption">Цена указана за всю программу выбранного потока. Условия других потоков могут отличаться.</p></aside><div class="catalog-results"><form class="results-query" id="catalog-search" role="search"><input name="query" value="${escape(f.query || '')}" aria-label="Название курса или центра" placeholder="Название курса или учебного центра"><button class="btn btn-green" type="submit">Найти ↗</button></form><div class="results-top"><span>Найдено курсов: <b id="results-count">${items.length}</b></span><select id="sort" aria-label="Сортировка">${optionList([['rating', 'По рейтингу'], ['price-asc', 'Сначала дешевле'], ['price-desc', 'Сначала дороже'], ['date', 'По дате старта']], f.sort || 'rating').replace('<option value="">Все</option>', '')}</select></div><div id="catalog-live" aria-live="polite">${catalogResults(f, items)}</div></div></div></div>`;
  }
  function showLabel(count) { return count ? `Показать ${count} ${plural(count, 'курс', 'курса', 'курсов')} ↗` : 'Ничего не найдено'; }
  function plural(n, one, few, many) { const a = n % 10, b = n % 100; return a === 1 && b !== 11 ? one : a >= 2 && a <= 4 && (b < 12 || b > 14) ? few : many; }
  function activeFilters(f) {
    const labels = { query: v => '«' + v + '»', city: v => v, subject: v => v, format: v => ORT.formats[v] || v, language: v => v, maxPrice: v => 'до ' + money(v), discount: () => 'Со скидкой', freeSeats: () => 'Есть места' };
    const chips = Object.keys(labels).filter(key => f[key]).map(key => { const text = labels[key](f[key]); return `<button type="button" class="filter-chip" data-action="remove-filter" data-key="${key}" aria-label="Убрать фильтр: ${escape(text)}">${escape(text)}<span aria-hidden="true">×</span></button>`; });
    return chips.length ? `<div class="active-filters">${chips.join('')}${chips.length > 1 ? '<button type="button" class="filter-clear" data-action="reset-filters">Сбросить всё</button>' : ''}</div>` : '';
  }
  function catalogResults(f, items) {
    return `${activeFilters(f)}<div class="course-grid">${items.map(courseCard).join('')}</div>${!items.length ? empty('Пока ничего не нашлось', 'Попробуй другой запрос или убери часть фильтров.', '#/catalog', 'Сбросить фильтры') : ''}`;
  }
  function favoriteResults(showCenters, query) {
    const terms = query.trim().toLocaleLowerCase('ru').split(/\s+/).filter(Boolean);
    const matches = (...fields) => terms.every(term => fields.filter(Boolean).join(' ').toLocaleLowerCase('ru').includes(term));
    if (showCenters) {
      const items = db.centers.filter(c => c.status === 'approved' && (db.favoriteCenters || []).includes(c.id)
        && matches(c.name, c.city, c.address));
      return items.length ? `<div class="center-grid">${items.map(centerDirectoryCard).join('')}</div>`
        : empty(query ? 'Центры не найдены' : 'Избранных центров пока нет', query ? 'Попробуйте другой запрос.' : 'Сохраните учебный центр, чтобы быстро вернуться к нему.', '#/centers', 'Учебные центры');
    }
    const items = db.courses.filter(c => c.moderation === 'approved' && center(c.centerId)?.status === 'approved'
      && c.cohorts.length && db.favorites.includes(c.id) && matches(c.title, c.subject, center(c.centerId)?.name));
    return items.length ? `<div class="course-grid">${items.map(courseCard).join('')}</div>`
      : empty(query ? 'Курсы не найдены' : 'Избранных курсов пока нет', query ? 'Попробуйте другой запрос.' : 'Нажмите на сердце в карточке курса, чтобы сохранить его.');
  }
  function favoritesPage() {
    const showCenters = current.params.get('tab') === 'centers';
    const query = current.params.get('query') || '';
    return `<div class="container favorites-page"><div class="page-head">${breadcrumbs('Избранное')}<h1>Избранное</h1></div>
      <nav class="favorite-switch" aria-label="Разделы избранного">
        <a href="#/favorites" class="btn ${showCenters ? 'btn-outline' : 'btn-green'}" ${showCenters ? '' : 'aria-current="page"'}>Курсы</a>
        <a href="#/favorites?tab=centers" class="btn ${showCenters ? 'btn-green' : 'btn-outline'}" ${showCenters ? 'aria-current="page"' : ''}>Центры</a>
      </nav>
      <form id="favorite-search" class="results-query" role="search">
        <input type="search" name="query" value="${escape(query)}" maxlength="150" aria-label="${showCenters ? 'Поиск по избранным центрам' : 'Поиск по избранным курсам'}"
          placeholder="${showCenters ? 'Найти центр по названию или адресу' : 'Найти курс по названию или предмету'}">
        <button type="submit" class="btn btn-green">Найти</button>
      </form>
      <div id="favorite-results">${favoriteResults(showCenters, query)}</div>
    </div>`;
  }
  function updateFavoriteSearch(form) {
    const query = form.elements.query.value.trim();
    const showCenters = current.params.get('tab') === 'centers';
    const params = new URLSearchParams();
    if (showCenters) params.set('tab', 'centers');
    if (query) params.set('query', query);
    history.replaceState(null, '', '#/favorites' + (params.size ? '?' + params : ''));
    current = {path: '/favorites', params};
    $('#favorite-results').innerHTML = favoriteResults(showCenters, query);
  }
  let liveTimer;
  function liveFilter() {
    const form = $('#filters-form'); if (!form) return;
    const values = Object.fromEntries(new FormData(form));
    const search = $('#catalog-search input'); if (search) values.query = search.value.trim();
    const sort = $('#sort'); if (sort && sort.value !== 'rating') values.sort = sort.value;
    const url = queryURL(values);
    history.replaceState(null, '', url);
    current.params = new URLSearchParams(url.split('?')[1] || '');
    const f = Object.fromEntries(current.params), items = ORT.search(db, f);
    $('#catalog-live').innerHTML = catalogResults(f, items);
    $('#results-count').textContent = items.length;
    $('#filter-submit').textContent = showLabel(items.length);
  }
  function coursePage(id) {
    const item = course(id), organization = item && center(item.centerId);
    if (!item || item.moderation !== 'approved' || organization?.status !== 'approved') return notFound();
    const options = item.cohorts.filter(c => c.status === 'open');
    const c = item.cohorts.find(c => c.id === Number(current.params.get('cohort'))) || options[0] || item.cohorts[0]; selectedCohort = c.id;
    const reviews = db.reviews.filter(r => r.courseId === item.id && r.status === 'approved');
    return `<div class="container"><div class="page-head">${breadcrumbs(item.title)}</div><div class="course-layout"><div class="course-content"><section class="detail-hero ${escape(item.color)}"><span class="detail-symbol" aria-hidden="true">${escape(item.symbol)}</span><a class="pill" href="#/center/${organization.id}">${escape(organization.name)} ✦ · ${escape(organization.city)}</a><h1>${escape(item.title)}</h1><p>${escape(item.description)}</p><div class="detail-tags">${item.tags.map(t => `<span>${escape(t)}</span>`).join('')}<span>${ratingLabel(item)}</span></div></section><section class="detail-section"><h2>Что будем изучать</h2><ol class="program-list">${item.program.map(p => `<li>${escape(p)}</li>`).join('')}</ol></section><section class="detail-section"><h2>Выбери свой поток</h2>${item.cohorts.map(group => `<div class="cohort-option"><div class="row-between"><h3>${escape(group.name)}</h3>${badge(group.status)}</div><p>${escape(group.schedule)} · ${escape(group.language)} · ${ORT.formats[group.format]}</p><p>${date(group.start)} — ${date(group.end)} · ${money(ORT.price(group))} за курс · ${ORT.available(group)} мест</p>${button('select-cohort', 'Выбрать этот поток', `data-id="${group.id}" ${group.status !== 'open' || !ORT.available(group) ? 'disabled' : ''}`, group.id === c.id ? 'btn-green' : 'btn-outline')}</div>`).join('')}</section><section class="detail-section"><h2>Преподаватели потока</h2>${(c.teachers || [{name:c.teacher,experience:c.experience,subjects:[],description:''}]).map(t => `<div class="teacher-row"><div class="avatar">${escape(t.name.split(' ').map(n => n[0]).slice(0, 2).join(''))}</div><div><h3>${escape(t.name)}</h3><p>Стаж: ${t.experience} лет${t.subjects?.length ? ' · ' + escape(t.subjects.join(', ')) : ''}</p>${t.description ? `<p>${escape(t.description)}</p>` : ''}</div></div>`).join('')}</section><section class="detail-section"><h2>Учебный центр</h2><h3>${escape(organization.name)} <span class="verified">✦</span></h3><p class="muted">${escape(organization.description)}</p><p class="muted">${escape(organization.city)}, ${escape(organization.address)}<br>${escape(organization.phone)}</p><a class="text-link" href="#/center/${organization.id}">Подробнее о центре ↗</a></section><section class="detail-section"><div class="row-between"><h2>Отзывы учеников</h2>${button('review-course', 'Оставить отзыв', `data-id="${item.id}"`)}</div>${reviews.length ? reviews.map(r => `<article class="review"><b>${escape(r.name)}</b> <span class="star">${'★'.repeat(r.rating)}</span><p>${escape(r.text)}</p><small>${date(r.date)}</small></article>`).join('') : '<p class="notice">Опубликованных отзывов пока нет. Отзыв можно оставить после принятия заявки центром.</p>'}</section></div><aside class="booking-panel"><span class="eyebrow">ТВОЙ ПЕРВЫЙ ШАГ</span><h3 class="spacer-top">Начнём подготовку?</h3><label>Поток<select id="cohort-select" data-course="${item.id}">${item.cohorts.map(x => `<option value="${x.id}" ${x.id === c.id ? 'selected' : ''}>${escape(x.name)}${x.status !== 'open' ? ' · набор закрыт' : ''}</option>`).join('')}</select></label><div class="price">${money(ORT.price(c))}</div>${ORT.price(c) < c.price ? `<span class="old-price">${money(c.price)}</span> <span class="badge">−${c.discount}% до ${date(c.discountUntil)}</span>` : ''}<small class="muted">Полная стоимость курса. Бронь: ${money(c.bookingFeeMode === 'percent' ? ORT.price(c) * c.fee / 100 : c.fee)}.</small><div class="booking-facts"><div><span>◷</span><div><b>${date(c.start)}</b><small>Старт обучения</small></div></div><div><span>▦</span><div><b>${escape(c.schedule)}</b><small>Расписание занятий</small></div></div><div><span>◎</span><div><b>${ORT.formats[c.format]} · ${escape(c.language)}</b><small>Формат и язык</small></div></div><div><span>↗</span><div><b>${ORT.available(c)} из ${c.capacity} мест</b><small>Свободно в потоке</small></div></div></div><button class="btn btn-green btn-wide" data-action="book" data-id="${c.id}" ${c.status !== 'open' || !ORT.available(c) ? 'disabled' : ''}>${c.status === 'open' && ORT.available(c) ? 'Подать заявку ↗' : 'Набор закрыт'}</button><button class="btn btn-outline btn-wide spacer-top" data-action="favorite" data-id="${item.id}">${db.favorites.includes(item.id) ? '♥ В избранном' : '♡ Сохранить курс'}</button><p class="notice">Заявка сохраняется в системе. После её рассмотрения центр подтвердит запись.</p></aside></div></div><div class="mobile-book-bar" aria-hidden="true"><div><b>${money(ORT.price(c))}</b><small>${escape(c.name)} · старт ${date(c.start)}</small></div><button class="btn btn-green" data-action="book" data-id="${c.id}" tabindex="-1" ${c.status !== 'open' || !ORT.available(c) ? 'disabled' : ''}>${c.status === 'open' && ORT.available(c) ? 'Подать заявку ↗' : 'Набор закрыт'}</button></div>`;
  }
  const centerGalleryKinds = {general: 'Фотографии', certificate: 'Сертификаты', achievement: 'Достижения учеников'};
  const centerLinkFields = [
    {name: 'website_url', key: 'websiteUrl', label: 'Сайт'},
    {name: 'instagram_url', key: 'instagramUrl', label: 'Instagram'},
    {name: 'tiktok_url', key: 'tiktokUrl', label: 'TikTok'},
    {name: 'facebook_url', key: 'facebookUrl', label: 'Facebook'},
  ];
  function centerAvatar(c) {
    const profile = (c.photos || []).find(photo => photo.kind === 'profile');
    return `<div class="profile-avatar center-avatar">${profile ? centerPhotoImage(profile)
      : `<span aria-hidden="true">${escape(c.mark || c.name.trim().slice(0, 1))}</span>`}</div>`;
  }
  function centerSocialLinks(c) {
    const links = centerLinkFields.filter(field => /^https?:\/\//i.test(c[field.key] || ''));
    return links.length ? `<div class="center-social-links">${links.map(field =>
      `<a href="${escape(c[field.key])}" target="_blank" rel="noopener noreferrer" class="btn btn-small btn-outline"><span>${field.label}</span> ↗</a>`).join('')}</div>` : '';
  }
  function centerProfileHeader(c, editable = false) {
    const count = (c.photos || []).filter(photo => photo.kind !== 'profile').length;
    return `<section class="panel center-profile-header">
      ${centerAvatar(c)}
      <div class="center-profile-bio">
        <p class="eyebrow">Учебный центр</p><h1 translate="no">${escape(c.name)}</h1>
        <p translate="no">${escape(c.city)}, ${escape(c.address)}</p>
        ${editable && c.description ? `<p class="center-description" translate="no">${escape(c.description.slice(0, 220))}${c.description.length > 220 ? '…' : ''}</p>` : ''}
        <p><span>Публикации:</span> <strong>${count}</strong></p>
        ${centerSocialLinks(c)}
        <div class="center-profile-actions">${editable
          ? button('edit-center-profile', 'Редактировать профиль', '', 'btn-green') + button('edit-center-avatar', 'Фото профиля')
            + (c.status === 'approved' ? `<a class="btn btn-small btn-outline" href="#/center/${c.id}">Посмотреть страницу центра</a>` : '')
          : centerFavoriteButton(c)}</div>
      </div>
    </section>`;
  }
  function centerGallery(c, editable = false) {
    const photos = (c.photos || []).filter(photo => photo.kind !== 'profile').slice().reverse();
    if (!photos.length) return '<p class="muted">Публикаций пока нет.</p>';
    return `<div class="center-photo-grid center-publications">${photos.map(photo => `<figure>
      <a href="/api/v1/center-photos/${Number(photo.id)}/" target="_blank" rel="noopener" title="Открыть изображение">${centerPhotoImage(photo)}</a>
      <figcaption><small>${centerGalleryKinds[photo.kind] || centerGalleryKinds.general}</small><span translate="no">${escape(photo.caption)}</span></figcaption>
      ${editable ? button('remove-center-photo', 'Удалить', `data-id="${Number(photo.id)}"`, 'btn-danger') : ''}
    </figure>`).join('')}</div>`;
  }
  function centerPhotoImage(photo) {
    return `<img src="/api/v1/center-photos/${Number(photo.id)}/" alt="${escape(photo.caption)}" loading="lazy" decoding="async">`;
  }
  function centerFavoriteButton(c) {
    const saved = (db.favoriteCenters || []).includes(c.id);
    return button('favorite-center', saved ? '♥ Центр в избранном' : '♡ В избранное',
      `data-id="${c.id}" aria-pressed="${saved}"`);
  }
  function centerDirectoryCard(c) {
    return `<article class="center-card center-directory-card">
        <div class="center-logo ${escape(c.color)}" aria-hidden="true">${escape(c.mark)}</div>
        <h2 class="spacer-top"><a class="center-card-link" href="#/center/${c.id}">${escape(c.name)}</a></h2>
        <p>${escape(c.description)}</p><p>${escape(c.city)}, ${escape(c.address)}</p>
        ${centerFavoriteButton(c)}
      </article>`;
  }
  function centersPage(id) {
    const organizations = db.centers.filter(c => c.status === 'approved');
    if (id) {
      const c = organizations.find(item => item.id === Number(id));
      if (!c) return notFound();
      const courses = ORT.search(db, {center: c.id});
      const teachers = [...new Map(courses.flatMap(item => item.cohorts.flatMap(group => group.teachers || []))
        .map(teacher => [teacher.id, teacher])).values()];
      return `<div class="container center-detail">
        <div class="page-head">${breadcrumbs(c.name)}${centerProfileHeader(c)}</div>
        <div class="center-info-grid">
          <section class="panel"><h2>О центре</h2><p class="center-description">${escape(c.description || 'Центр пока не добавил описание.')}</p>
            ${c.phone ? `<a class="text-link" href="tel:${escape(c.phone.replace(/[^\d+]/g, ''))}">${escape(c.phone)}</a>` : ''}</section>
          <section class="panel"><h2>Об обучении</h2><p class="center-description">${escape(c.trainingDescription || 'Программы, расписание и условия записи доступны в карточках курсов центра.')}</p>
            ${courses.length ? '<a class="text-link" href="' + queryURL({center: c.id}) + '">Курсы центра ↗</a>' : ''}</section>
        </div>
        <section class="section center-section"><h2>Публикации</h2>${centerGallery(c)}</section>
        ${teachers.length ? `<section class="section center-section"><h2>Преподаватели</h2><div class="center-info-grid">${teachers.map(teacher => `<article class="panel"><h3>${escape(teacher.name)}</h3><p>${escape((teacher.subjects || []).join(', '))}</p><p>${escape(teacher.description || '')}</p></article>`).join('')}</div></section>` : ''}
        <section class="section center-section"><h2>Программы центра</h2>
          ${courses.length ? `<div class="course-grid">${courses.map(courseCard).join('')}</div>` : '<p class="muted">Пока нет курсов с открытым набором.</p>'}
        </section>
      </div>`;
    }
    return `<div class="container"><div class="page-head">${breadcrumbs('Учебные центры')}
      <h1>Учебные центры</h1><p>Познакомьтесь с центрами, преподавателями и программами подготовки.</p></div>
      ${organizations.length ? `<div class="center-grid">${organizations.map(centerDirectoryCard).join('')}</div>` : empty('Центров пока нет', 'Здесь появятся подтверждённые учебные центры.')}
    </div>`;
  }
  function trialsPage() {
    const freeOnly = current.params.has('free');
    const items = db.trials.filter(t => center(t.centerId)?.status === 'approved' && (!freeOnly || t.price === 0));
    const paymentNote = current.params.get('payment') === 'cancelled' ? '<p class="notice warning">Оплата не завершена. Место будет удерживаться до окончания платёжной сессии; вы можете попробовать снова.</p>' : '';
    return `<div class="container"><div class="page-head">${breadcrumbs('Пробные тесты')}<span class="eyebrow">ПОЗНАКОМЬСЯ С ЭКЗАМЕНОМ</span><h1>Попробуй. Пойми. Подготовься<span style="color:var(--green)">.</span></h1><p>Узнай свой уровень без лишнего волнения. Пробный тест — хорошая точка старта.</p></div>${paymentNote}<div class="subject-tabs"><a href="#/trials" class="chip ${!freeOnly ? 'active' : ''}">Все тесты</a><a href="#/trials?free=1" class="chip ${freeOnly ? 'active' : ''}">Бесплатные</a></div><div class="trial-grid">${items.map(t => {
      const registered = db.trialRegistrations.some(r => r.testId === t.id && r.userId === user()?.id && r.status === 'registered');
      const pendingPayment = db.trialRegistrations.some(r => r.testId === t.id && r.userId === user()?.id && r.status === 'pending_payment');
      const paymentUnavailable = t.price > 0 && !db.paymentsEnabled;
      return `<article class="trial-card"><div class="trial-date"><div class="date-square"><b>${date(t.date, { day: 'numeric' }).replace(/\D/g, '')}</b>${date(t.date, { month: 'short' }).replace(/^\d+\s/, '')}</div><span class="badge">${t.price ? money(t.price) : 'Бесплатно'}</span></div><h2>${escape(t.title)}</h2><a class="center-line" href="#/center/${t.centerId}">${escape(center(t.centerId).name)} ✦</a><p>${escape(t.description)}</p><div class="trial-facts"><span>◷ ${date(t.date, { hour: '2-digit', minute: '2-digit' })}</span><span>⌖ ${escape(t.address)}</span><span>▦ ${t.duration} минут · ${Math.max(0, t.capacity - t.enrolled)} свободных мест</span></div>${paymentUnavailable ? '<p class="notice warning">Оплата временно недоступна.</p>' : ''}${button('trial-book', registered ? 'Вы записаны ✓' : paymentUnavailable ? 'Оплата недоступна' : pendingPayment ? 'Продолжить оплату' : t.price ? 'Оплатить и записаться' : 'Записаться на тест ↗', `data-id="${t.id}" ${registered || paymentUnavailable || t.enrolled >= t.capacity && !pendingPayment || new Date(t.date) < new Date() ? 'disabled' : ''}`, 'btn-green')}</article>`;
    }).join('')}</div>${!items.length ? empty('Тесты скоро появятся', 'Здесь будут ближайшие пробные тесты.', '#/trials', 'Все тесты') : ''}</div>`;
  }
  const dashboardLinks = {
    student: [['profile', 'Профиль'], ['applications', 'Мои заявки'], ['tests', 'Мои тесты']],
    center: [['overview', '◎ Обзор'], ['courses', '▦ Курсы и потоки'], ['teachers', '◉ Преподаватели'],
      ['applications', '↗ Заявки'], ['students', '◉ Ученики'], ['tests', '◷ Пробные тесты'], ['profile', '⚙ Профиль центра']],
    admin: [['overview', '◎ Обзор'], ['centers', '◇ Центры'], ['courses', '▦ Курсы'], ['reviews', '☆ Отзывы'],
      ['users', '◉ Пользователи'], ['payments', 'Платежи'], ['categories', '≡ Категории'], ['logs', '◷ Журнал'], ['profile', '⚙ Безопасность']],
  };
  function dashboardMenu(role, tab) {
    const logoutClass = {center: 'btn btn-outline center-logout', admin: 'admin-logout'}[role] || '';
    return dashboardLinks[role].map(([id, text]) =>
      `<a ${tab === id ? 'class="active" aria-current="page"' : ''} href="#/dashboard/${role}/${id}">${text}</a>`).join('')
      + `<button type="button" data-action="logout" class="${logoutClass}">Выйти</button>`;
  }
  function dashboardShell(role, tab, body) {
    const name = role === 'center' ? center(session.centerId)?.name || 'Мой центр' : user()?.name || roleName(role);
    return `<div class="container dashboard-layout ${role}-dashboard"><aside class="dashboard-sidebar"><div class="dashboard-user"><div class="avatar">${escape(name.slice(0, 1))}</div><b>${escape(name)}</b><small>${roleName(role)}</small></div><nav class="side-nav" aria-label="Кабинет">${dashboardMenu(role, tab)}</nav></aside><div class="dashboard-main">${!storageAvailable ? '<p class="notice warning">Локальная память браузера недоступна. Изменения сохраняются только до закрытия страницы.</p>' : ''}${body}</div></div>`;
  }
  function dashTitle(title, description, action = '') { return `<div class="dashboard-title"><div><h1>${title}</h1><p>${description}</p></div>${action}</div>`; }
  function stats(values) { return `<div class="stat-grid">${values.map(([title, value]) => `<div class="stat"><span>${title}</span><b>${value}</b></div>`).join('')}</div>`; }
  function table(headers, rows) { return `<div class="data-table-wrap"><table class="data-table"><thead><tr>${headers.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.length ? rows.join('') : `<tr><td colspan="${headers.length}">Пока нет данных.</td></tr>`}</tbody></table></div>`; }
  function applicationRow(a, asCenter = false) {
    const item = course(a.courseId), group = ORT.findCohort(db, a.cohortId)?.cohort;
    const accepted = a.status === 'accepted';
    const fee = Number(a.bookingAmount || 0), balance = Number(a.balanceDue || 0), paid = Number(a.paidAmount || 0);
    const paymentInfo = accepted ? `<p>Бронь: ${fee > 0 ? money(fee) : 'не требуется'} · ${fee > 0 ? (a.bookingPaid ? 'оплачена' : 'ожидает оплаты') : ''}</p><p>Получено: ${money(paid)} · Остаток: ${money(balance)}</p><p>${badge(a.payment)}</p>${(a.paymentHistory || []).filter(payment => payment.status === 'succeeded').map(payment => `<p class="filter-caption">${payment.purpose === 'booking' ? 'Бронь' : 'Оплата курса'} · ${payment.method === 'cash' ? 'наличные' : 'онлайн'} · ${money(payment.amount)}</p>`).join('')}` : '';
    const canRecordCash = asCenter && accepted && !a.onlineCheckoutActive;
    const centerPaymentAction = canRecordCash && Number(a.bookingDue) > 0
      ? button('cash-payment', 'Отметить бронь наличными', `data-id="${a.id}" data-purpose="booking"`, 'btn-green')
      : canRecordCash && a.canPayBalance && balance > 0
        ? button('cash-payment', 'Отметить оплату остатка', `data-id="${a.id}" data-purpose="balance"`, 'btn-green') : '';
    const bookingDue = Number(a.bookingDue) > 0;
    const paymentLabel = a.payment === 'payment-pending' ? 'Продолжить онлайн-оплату'
      : bookingDue ? 'Оплатить бронь онлайн' : 'Оплатить остаток онлайн';
    const studentPaymentAction = !asCenter && accepted && db.paymentsEnabled && (Number(a.bookingDue) > 0 || a.canPayBalance && balance > 0)
      ? button('pay-application', paymentLabel, `data-id="${a.id}" data-purpose="${bookingDue ? 'booking' : 'balance'}"`, 'btn-green') : '';
    return `<article class="application-row"><div>${badge(a.status)}<h3>${escape(asCenter ? a.name : item?.title)}</h3><p>${escape(asCenter ? item?.title + ' · ' + a.phone : center(a.centerId)?.name)} · ${escape(group?.name)}</p><p>${escape(group?.schedule)} · Подана ${date(a.created)}</p><p>Стоимость программы: ${money(a.price)}</p>${paymentInfo}${a.comment ? `<p>Комментарий: ${escape(a.comment)}</p>` : ''}${a.reason ? `<p>Решение центра: ${escape(a.reason)}</p>` : ''}</div><div class="application-actions">${asCenter ? (a.status === 'pending' ? button('decide', 'Принять', `data-id="${a.id}" data-status="accepted"`, 'btn-green') + button('reject-application', 'Отклонить', `data-id="${a.id}"`, 'btn-danger') : centerPaymentAction) : (['pending','accepted'].includes(a.status) ? button('cancel-application','Отменить',`data-id="${a.id}"`) : '') + (accepted && !db.reviews.some(r => r.applicationId === a.id) ? button('review','Оставить отзыв',`data-id="${a.id}"`) : '') + (accepted ? button('confirmation','Подтверждение',`data-id="${a.id}"`) : '') + studentPaymentAction}</div></article>`;
  }


  function profileForm(isCenter = false) {
    const u = user(), c = isCenter ? center(session.centerId) : null;
    return `<form id="${isCenter ? 'center-profile-form' : 'profile-form'}" class="panel"><h2>${isCenter ? 'Информация о центре' : 'Личные данные'}</h2><div class="form-grid"><label>${isCenter ? 'Название центра' : 'Имя и фамилия'}<input name="name" required maxlength="150" value="${escape(c?.name || u?.name)}" autocomplete="name"></label><label>Телефон<input name="phone" type="tel" required pattern="[+0-9 ()-]{9,20}" maxlength="20" value="${escape(c?.phone || u?.phone)}" autocomplete="tel"></label><label>Электронная почта<input name="email" type="email" readonly aria-readonly="true" title="Подтверждённую почту нельзя изменить" value="${escape(u?.email)}" autocomplete="email"></label><label>Город<select name="city">${optionList(['Бишкек', 'Ош', 'Каракол'], c?.city || u?.city).replace('<option value="">Все</option>', '')}</select></label>${isCenter ? `<label class="full">Адрес<input name="address" required maxlength="250" value="${escape(c?.address)}"></label><label class="full">О центре<textarea name="description" required maxlength="2000">${escape(c?.description)}</textarea></label><label class="full">Об обучении<textarea name="training_description" maxlength="3000" placeholder="Как проходят занятия, что входит в программу">${escape(c?.trainingDescription || '')}</textarea></label>${centerLinkFields.map(field => `<label>${field.label}<input type="url" name="${field.name}" maxlength="400" placeholder="https://" value="${escape(c?.[field.key] || '')}"></label>`).join('')}` : `<label class="full">Школа<input name="school" maxlength="150" value="${escape(u?.school || '')}"></label>`}</div><div class="form-error" role="alert"></div><div class="form-actions"><button class="btn btn-green" type="submit">Сохранить изменения ✓</button></div><p class="notice spacer-top">Поля профиля сохраняются в системе. Контакты из заявки доступны выбранному центру и администрации. Название, адрес и телефон учебного центра публикуются в каталоге после проверки.</p></form>`;
  }
  function cardsPage() {
    const note = { done: 'Данные карты переданы в Stripe. Карта появится в списке после подтверждения платёжной системой.', cancelled: 'Добавление карты отменено.' }[current.params.get('setup')];
    return dashTitle('Банковские карты', 'Карты хранятся в Stripe и привязаны только к вашему аккаунту. Номер карты и CVC не передаются на сервер Багыт.', '<button class="btn btn-green btn-small" data-action="add-card">Добавить карту ↗</button>') + (note ? `<p class="notice">${note}</p>` : '') + '<section class="panel" id="cards-panel" aria-live="polite"><p class="muted">Загружаем сохранённые карты…</p></section>';
  }
  const setupStatuses = { pending: 'Ожидает подтверждения Stripe', succeeded: 'Карта привязана', failed: 'Не удалось привязать карту' };
  let cardsTicket = 0;
  async function loadCards() {
    const panel = $('#cards-panel'); if (!panel) return;
    const ticket = ++cardsTicket;
    let data;
    try { data = await api('billing/cards/'); }
    catch (error) { if (ticket === cardsTicket && panel.isConnected) panel.innerHTML = `<p class="form-error" role="alert">${escape(error.message)}</p>${button('refresh-cards', 'Повторить')}`; return; }
    if (ticket !== cardsTicket || !panel.isConnected) return;
    if (!data.enabled) { panel.innerHTML = '<p class="muted">Онлайн-оплата пока не подключена. Сохранение карт станет доступно после настройки платёжной системы.</p>'; document.querySelector('[data-action="add-card"]')?.setAttribute('disabled', ''); return; }
    const setup = data.setup ? `<p class="filter-caption">Последняя привязка: ${badge(data.setup.status === 'succeeded' ? 'approved' : data.setup.status === 'failed' ? 'rejected' : 'pending', setupStatuses[data.setup.status])} ${data.setup.status === 'pending' ? button('refresh-cards', 'Обновить статус') : ''}</p>` : '';
    const mode = data.environment === 'test' ? '<p class="notice warning">Тестовый режим Stripe: используйте только тестовые карты, реальные списания не производятся.</p>' : '';
    const cards = data.cards.length ? data.cards.map(c => `<article class="application-row"><div><h3>${escape(c.brand.toUpperCase())} •••• ${escape(c.last4)}</h3><p class="muted">Действует до ${escape(String(c.expMonth).padStart(2, '0'))}/${escape(c.expYear)}</p></div><div class="application-actions">${button('delete-card', 'Удалить', `data-id="${c.id}"`, 'btn-danger')}</div></article>`).join('') : '<p class="muted">Сохранённых карт пока нет.</p>';
    panel.innerHTML = mode + setup + cards;
  }
  function openStudentProfileEditor() {
    requireRole('student');
    openModal(`<h2 id="modal-title">Редактировать профиль</h2>
      <form class="panel" id="avatar-form"><h3>Фото профиля</h3>
        <label>Выбрать фото<input type="file" name="photo" accept="image/jpeg,image/png,image/webp" required></label>
        <div class="form-error" role="alert"></div>
        <div class="form-actions"><button class="btn btn-green" type="submit">Сохранить фото</button>
          ${session.avatarVersion ? button('remove-avatar', 'Удалить фото', 'type="button"') : ''}</div>
      </form>${profileForm()}${passwordForm()}`);
  }
  function editCenterProfile() {
    requireRole('center');
    openModal(`<h2 id="modal-title">Редактировать профиль центра</h2>${profileForm(true)}${passwordForm()}`, true);
  }
  function editCenterAvatar(c) {
    requireRole('center');
    const avatar = (c.photos || []).find(photo => photo.kind === 'profile');
    openModal(`<h2 id="modal-title">Фото профиля</h2>${centerAvatar(c)}
      <form id="center-avatar-form" class="spacer-top">
        <label>Выбрать фото<input type="file" name="photo" accept="image/jpeg,image/png,image/webp" required></label>
        <div class="form-error" role="alert"></div>
        <div class="form-actions"><button type="submit" class="btn btn-green">Сохранить фото</button>
        ${avatar ? button('remove-center-photo', 'Удалить фото', `data-id="${Number(avatar.id)}" type="button"`) : ''}</div>
      </form>`);
  }
  function centerGalleryEditor(c) {
    const photoCount = (c.photos || []).filter(photo => photo.kind !== 'profile').length;
    return `<section class="panel"><h2>Публикации</h2>
      <p class="muted">Добавляйте фотографии занятий, сертификатов и достижений учеников. Публикуйте фото учеников с их согласия.</p>
      ${photoCount < 60 ? `<form id="center-photo-form" class="center-upload-form" data-remaining="${60 - photoCount}">
        <div class="form-grid"><label>Раздел<select name="kind">${optionList(Object.entries(centerGalleryKinds), 'general').replace('<option value="">Все</option>', '')}</select></label>
        <label>Изображения<input type="file" name="photo" accept="image/jpeg,image/png,image/webp" required multiple></label>
        <label class="full">Подпись к выбранным фото<input name="caption" maxlength="120" placeholder="Необязательно"></label></div>
        <div class="form-error" role="alert"></div><p class="muted" data-upload-progress aria-live="polite"></p>
        <div class="form-actions"><button type="submit" class="btn btn-green">Загрузить фото</button></div>
      </form>` : '<p class="notice">Галерея заполнена. Удалите фотографию, чтобы добавить новую.</p>'}
      ${centerGallery(c, true)}
    </section>`;
  }
  async function uploadCenterPhotos(form, values) {
    const files = [...form.elements.photo.files];
    if (files.length > Number(form.dataset.remaining)) {
      throw new Error('Можно добавить не более 60 фотографий в галерею.');
    }
    const progress = form.querySelector('[data-upload-progress]');
    let saved = 0;
    const failed = [];
    for (const file of files) {
      try {
        const image = await photoToJpeg(file, 1280);
        await api('center/photos/', 'POST', {image, kind: values.kind, caption: values.caption});
        saved++;
      } catch (error) {
        failed.push({name: file.name, reason: error.message});
      }
      progress.textContent = `Загружено: ${saved} / ${files.length}`;
    }
    if (saved) await refresh();
    if (failed.length) {
      const message = 'Не удалось загрузить: ' + failed.map(file => file.name).join(', ') + '. ' + failed[0].reason;
      if (saved) toast(message);
      else throw new Error(message);
    } else toast('Фотографии загружены.');
  }
  async function photoToJpeg(file, limit) {
    if (!file || !['image/jpeg', 'image/png', 'image/webp'].includes(file.type) || file.size > 12 * 1024 * 1024) {
      throw new Error('Выберите фото в формате JPEG, PNG или WebP размером до 12 МБ.');
    }
    const bitmap = await createImageBitmap(file).catch(() => { throw new Error('Не удалось открыть фотографию.'); });
    const canvas = document.createElement('canvas');
    const scale = Math.min(1, limit / Math.max(bitmap.width, bitmap.height));
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext('2d');
    context.fillStyle = '#fff';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    for (const quality of [0.85, 0.7, 0.55, 0.4]) {
      const image = canvas.toDataURL('image/jpeg', quality).split(',')[1];
      if (image && image.length <= 560000) return image;
    }
    throw new Error('Не удалось уменьшить фотографию. Выберите другой файл.');
  }
  function progressBar(label, value, max, valueLabel, variant = '') {
    const percent = max > 0 ? Math.min(100, value / max * 100) : 0;
    return `<div class="progress-bar-row ${variant}"><span>${escape(label)}</span><b>${escape(valueLabel)}</b>
      <span class="progress-track" aria-hidden="true"><span style="width:${percent}%"></span></span></div>`;
  }
  function durationLabel(minutes) {
    const hours = Math.floor(minutes / 60);
    const remainder = minutes % 60;
    return hours ? hours + ' ч' + (remainder ? ' ' + remainder + ' мин' : '') : remainder + ' мин';
  }
  function studentProgress(tests) {
    const subjects = new Map();
    let testMinutes = 0, preparation = 0;
    for (const registration of tests) {
      if (registration.status !== 'attended') continue;
      const trial = db.trials.find(t => t.id === registration.testId);
      if (!trial) continue;
      testMinutes += trial.duration;
      preparation += registration.preparationMinutes || 0;
      for (const {label, score} of trialResultScores(registration.result)) {
        const key = label.trim().toLocaleLowerCase('ru');
        if (!subjects.has(key)) subjects.set(key, {subject: label, scores: []});
        subjects.get(key).scores.push(score);
      }
    }
    const scoreScale = Math.max(1, ...[...subjects.values()].flatMap(entry => entry.scores));
    const number = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 1});
    const courseSpend = Number(db.studySpending?.courses || 0);
    const trialSpend = Number(db.studySpending?.tests || 0);
    const totalSpend = courseSpend + trialSpend;
    const courseTime = db.courseAttendance?.minutes || 0;
    const attendedLessons = db.courseAttendance?.lessons || 0;
    const totalTime = courseTime + testMinutes + preparation;
    return `<div class="student-progress">
      <section class="panel progress-panel"><h3>Результаты по предметам</h3>
        ${subjects.size ? `<div class="subject-progress">${[...subjects.values()].map(({subject, scores}) => {
          const best = Math.max(...scores);
          const average = scores.reduce((sum, score) => sum + score, 0) / scores.length;
          return `<section class="subject-progress-item"><h4>${escape(subject)}</h4>
            <p class="muted">Попыток: ${scores.length}</p>
            ${progressBar('Лучший балл', best, scoreScale, number.format(best))}
            ${progressBar('Средний балл', average, scoreScale, number.format(average), 'progress-secondary')}
          </section>`;
        }).join('')}</div>` : '<p class="muted">Результаты появятся здесь после публикации учебным центром.</p>'}
      </section>
      <section class="panel progress-panel"><h3>Расходы на обучение</h3><strong class="progress-total">${money(totalSpend)}</strong>
        ${progressBar('Курсы', courseSpend, totalSpend, money(courseSpend))}
        ${progressBar('Пробные тесты', trialSpend, totalSpend, money(trialSpend), 'progress-secondary')}
        <p class="muted">Подтверждённые онлайн и наличные оплаты.</p>
      </section>
      <section class="panel progress-panel"><h3>Учебное время</h3><strong class="progress-total">${durationLabel(totalTime)}</strong>
        ${progressBar('Занятия на курсах', courseTime, totalTime, durationLabel(courseTime))}
        ${progressBar('Пройденные тесты', testMinutes, totalTime, durationLabel(testMinutes), 'progress-secondary')}
        ${progressBar('Записанная подготовка', preparation, totalTime, durationLabel(preparation), 'progress-secondary')}
        <p class="muted"><span>Подтверждённые посещения занятий:</span> ${attendedLessons}.</p>
      </section>
    </div>`;
  }
  function trialResultScores(result) {
    if (!result) return [];
    if (result.score != null) return [{label: result.subject, score: result.score}];
    return generalTrialSections.flatMap(([key, label]) =>
      result.sectionScores?.[key] == null ? [] : [{label, score: result.sectionScores[key]}]);
  }
  function trialResultDetails(result) {
    if (!result) return '';
    return `<div class="trial-published-result">
      <dl class="trial-result-scores">${trialResultScores(result).map(({label, score}) =>
        `<div><dt>${escape(label)}</dt><dd>${escape(score)}</dd></div>`).join('')}
        ${result.totalScore != null ? `<div class="trial-result-total"><dt>Общий балл</dt><dd>${escape(result.totalScore)}</dd></div>` : ''}
      </dl>
      ${result.feedback ? `<div class="trial-feedback"><strong>Что подтянуть</strong><p translate="no">${escape(result.feedback)}</p></div>` : ''}
    </div>`;
  }
  function studentProfile(applications, tests) {
    const student = user();
    const photo = session.avatarVersion
      ? `<img src="/api/v1/me/avatar/?v=${encodeURIComponent(session.avatarVersion)}" alt="Фото профиля">`
      : `<span aria-hidden="true">${escape(student.name.trim().slice(0, 1).toUpperCase())}</span>`;
    const details = [student.city, student.school].filter(Boolean).map(escape).join(' · ');
    return `<section class="panel student-profile-card">
      <div class="profile-avatar">${photo}</div>
      <div><span class="eyebrow">Абитуриент</span><h1>${escape(student.name)}</h1>
      ${details ? `<p>${details}</p>` : ''}
      ${button('edit-student-profile', 'Редактировать профиль')}</div>
    </section>
    <section aria-labelledby="student-overview" class="student-overview">
      <h2 id="student-overview">Обзор</h2>
      ${stats([['На рассмотрении', applications.filter(a => a.status === 'pending').length],
        ['Зачислений на курсы', applications.filter(a => a.status === 'accepted').length],
        ['Записей на тесты', tests.filter(t => t.status === 'registered').length]])}
      ${studentProgress(tests)}
      <a class="text-link profile-cards-link" href="#/dashboard/student/cards">Банковские карты ↗</a>
    </section>`;
  }
  function studentDashboard(tab) {
    const mine = db.applications.filter(a => a.userId === user().id).slice().reverse();
    const tests = db.trialRegistrations.filter(r => r.userId === user().id && ['registered', 'pending_payment', 'attended', 'missed'].includes(r.status));
    let body = '';
    if (tab === 'profile' || tab === 'overview') body = studentProfile(mine, tests);
    else if (tab === 'cards') body = cardsPage();
    else if (tab === 'tests') {
      const returned = current.params.get('trialPayment');
      const verifying = tests.some(r => r.status === 'pending_payment' && (returned === 'done' || returned === String(r.id)));
      body = dashTitle('Твои пробные тесты', 'Для платного теста запись подтверждается после оплаты.');
      if (verifying) body += '<p class="notice" role="status">Проверяем оплату в Stripe. Статус записи обновится автоматически.</p>';
      body += tests.length ? `<section class="panel">${tests.map(r => {
        const trial = db.trials.find(t => t.id === r.testId);
        if (!trial) return '';
        const pending = r.status === 'pending_payment';
        const checkingPayment = pending && (returned === 'done' || returned === String(r.id));
        const starts = Date.parse(trial.date);
        const ends = trialEnd(trial);
        const now = serverNow();
        const ended = now >= ends;
        const inProgress = r.status === 'registered' && now >= starts && !ended;
        const attrs = `data-id="${escape(r.id)}"`;
        let action = '';
        if (pending && !checkingPayment && now < starts) action = button('trial-pay', 'Оплатить сейчас', attrs, 'btn-green');
        if (r.status === 'registered' && now < starts) action = button('cancel-trial', 'Отменить запись', attrs);
        const waiting = ended && !r.result && ['registered', 'attended'].includes(r.status);
        return `<article class="application-row">
          <div>${badge(r.status)}<h3>${escape(trial.title)}</h3>
          <p>${date(trial.date, { hour: '2-digit', minute: '2-digit' })} · ${escape(trial.address)}</p>
          <p>${trial.price ? money(trial.price) : 'Бесплатно'}${pending && !checkingPayment && now < starts ? ' · оплатите, чтобы подтвердить место' : ''}</p>
          ${inProgress ? `<p class="trial-live"><strong>Тест идёт.</strong> <span>Окончание:</span> ${date(new Date(ends).toISOString(), {hour: '2-digit', minute: '2-digit'})} <span>по Бишкеку</span></p>` : ''}
          ${waiting ? '<p class="notice">Ожидаем публикации результата учебным центром.</p>' : ''}
          ${r.status === 'missed' ? '<p class="notice">Вы не пришли на этот тест.</p>' : ''}
          ${trialResultDetails(r.result)}</div>
          <div class="application-actions">${action}</div>
        </article>`;
      }).join('')}</section>` : empty('Твой первый тест впереди', 'Выбери пробный ОРТ, чтобы узнать свой уровень.', '#/trials', 'Выбрать тест');
    }
    else {
      const paymentNote = { done: 'Спасибо! Проверяем оплату и обновим статус заявки автоматически.', cancelled: 'Оплата отменена. Вы можете вернуться к ней в любое время.' }[current.params.get('payment')];
      body = (paymentNote ? `<p class="notice">${paymentNote}</p>` : '')
        + dashTitle('Мои заявки', 'Статусы заявок, бронь и оплата курсов.', '<a class="btn btn-green btn-small" href="#/catalog">Найти курс ↗</a>');
      body += mine.length ? `<section class="panel"><h2>История заявок</h2>${mine.map(a => applicationRow(a)).join('')}</section>`
        : empty('Заявок пока нет', 'Здесь появятся курсы, на которые вы подали заявку.');
    }
    return dashboardShell('student', tab === 'overview' ? 'profile' : tab, body);
  }
  function centerRanking(title, description, rows, emptyMessage, formatValue, variant = '', scale = null) {
    const ranked = rows.slice().sort((a, b) => b.value - a.value || a.label.localeCompare(b.label, 'ru'));
    const max = scale ?? (ranked[0]?.value || 0);
    return `<section class="panel center-ranking"><h2>${escape(title)}</h2>
      <p class="muted">${escape(description)}</p>
      ${ranked.length ? `<div class="center-ranking-list" ${ranked.length > 6 ? 'tabindex="0" role="region" aria-label="' + escape(title) + '"' : ''}>
        ${ranked.map(row => progressBar(row.label, row.value, max, formatValue(row), variant)).join('')}
      </div>` : `<p class="center-ranking-empty">${escape(emptyMessage)}</p>`}
    </section>`;
  }
  function centerOverview(centerInfo, courses, applications) {
    const today = new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Bishkek'});
    const openCohorts = courses.flatMap(course => {
      if (centerInfo.status !== 'approved' || course.moderation !== 'approved') return [];
      return course.cohorts
        .filter(group => group.status === 'open' && group.end >= today && group.enrolled < group.capacity)
        .map(group => ({...group, courseId: course.id, courseTitle: course.title}));
    });
    const openIds = new Set(openCohorts.map(group => group.id));
    const demand = new Map(openCohorts.map(group => [group.courseId, {label: group.courseTitle, value: 0}]));
    const revenue = new Map(courses.map(course => [course.id, {label: course.title, value: 0}]));
    for (const application of applications) {
      const courseDemand = demand.get(application.courseId);
      if (courseDemand && openIds.has(application.cohortId) && application.status !== 'cancelled') courseDemand.value++;
      const courseRevenue = revenue.get(application.courseId);
      if (courseRevenue) courseRevenue.value += Math.round(Number(application.paidAmount || 0) * 100);
    }
    const attendance = db.trials.filter(trial => trial.centerId === centerInfo.id
      && trialEnd(trial) <= serverNow())
      .flatMap(trial => {
        const counts = db.centerTrialAttendance?.[trial.id];
        if (!counts?.booked) return [];
        return [{label: trial.title + ' · ' + date(trial.date, {month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit'}),
          value: counts.attended, booked: counts.booked}];
      });
    const occupancy = openCohorts.map(group => ({
      label: group.courseTitle + ' · ' + group.name,
      value: group.enrolled / group.capacity * 100,
      enrolled: group.enrolled, capacity: group.capacity,
    }));
    return stats([
      ['Новых заявок', applications.filter(a => a.status === 'pending').length],
      ['Открытых потоков', openCohorts.length],
      ['Зачислено учеников', applications.filter(a => a.status === 'accepted').length],
    ]) + `<div class="center-overview-charts">
      ${centerRanking('Спрос на открытые курсы', 'Заявки на потоки с открытым набором, без отменённых.',
        [...demand.values()], 'Сейчас нет потоков с открытым набором.', row => String(row.value))}
      ${centerRanking('Посещаемость пробных тестов', 'Учитываются участники завершённых тестов, которых центр отметил как пришедших.',
        attendance, 'Пока нет завершённых тестов с подтверждёнными записями.', row => `${row.value} из ${row.booked}`, 'progress-secondary')}
      ${centerRanking('Выручка по курсам', 'Подтверждённые онлайн и наличные оплаты за всё время.',
        [...revenue.values()].filter(row => row.value > 0), 'По курсам пока нет подтверждённых оплат.', row => money(row.value / 100))}
      ${centerRanking('Заполняемость открытых потоков', 'Зачисленные ученики и вместимость каждого потока.',
        occupancy, 'Сейчас нет потоков с открытым набором.', row => `${row.enrolled} из ${row.capacity} мест`, 'progress-secondary', 100)}
    </div>`;
  }
  let centerTrialState = null;
  function trialFormatFields(trial = {}) {
    const general = trial.resultFormat === 'general';
    return `<label>Формат теста<select name="result_format">
      <option value="subject" ${general ? '' : 'selected'}>Предметный тест</option>
      <option value="general" ${general ? 'selected' : ''}>Общий тест</option>
    </select></label>
    <label class="trial-format-subject" ${general ? 'hidden' : ''}>Предмет
      <input name="subject" list="trial-subjects" maxlength="100" value="${escape(trial.subject || trial.title || '')}" ${general ? 'disabled' : 'required'}>
    </label><datalist id="trial-subjects">${db.categories.map(name => `<option value="${escape(name)}"></option>`).join('')}</datalist>`;
  }
  function centerTrialList(c) {
    const trials = db.trials.filter(t => t.centerId === c.id).slice().reverse();
    return dashTitle('Пробные тесты', 'Откройте тест, чтобы посмотреть список участников и опубликовать результаты.',
      button('trial-form', '+ Добавить тест', '', 'btn-green'))
      + `<div class="panel">${table(['Мероприятие', 'Дата', 'Участники', 'Стоимость', 'Действия'], trials.map(t =>
        `<tr><td><strong>${escape(t.title)}</strong><br><small>${t.resultFormat === 'general' ? 'Общий тест' : 'Предметный тест'}</small></td>
        <td>${date(t.date, {hour: '2-digit', minute: '2-digit'})}</td><td>${t.enrolled} / ${t.capacity}</td>
        <td>${t.price ? money(t.price) : 'Бесплатно'}</td><td><a class="btn btn-small btn-outline" href="#/dashboard/center/tests?trial=${t.id}">Участники ↗</a></td></tr>`))}</div>`;
  }
  function centerTrialPage(c, id) {
    const trial = db.trials.find(t => t.id === Number(id) && t.centerId === c.id);
    if (!trial) return notFound();
    return `<a class="text-link" href="#/dashboard/center/tests">← Все пробные тесты</a>
      ${dashTitle(escape(trial.title), date(trial.date, {hour: '2-digit', minute: '2-digit'}))}
      <section class="panel" id="center-trial-participants" data-trial="${trial.id}" aria-live="polite"><p class="muted">Загружаем участников…</p></section>`;
  }
  function centerTrialSpreadsheet(id, closed) {
    return `<section class="trial-spreadsheet" aria-labelledby="trial-spreadsheet-title">
      <div class="row-between"><h3 id="trial-spreadsheet-title">Результаты в Excel</h3>
      <a class="btn btn-small btn-outline" href="/api/v1/center/trial-tests/${id}/results-file/" download="test-${id}-results.xlsx">Скачать список (.xlsx)</a></div>
      ${closed ? `<p class="muted">Заполните баллы в скачанном файле. Если у ученика нет результата и все поля баллов пусты, он будет отмечен как не пришедший. Уже опубликованные результаты с пустыми баллами в файле сохранятся.</p>
        <form id="center-trial-upload-form" data-id="${id}">
          <label>Заполненный файл Excel<input type="file" name="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" required></label>
          <div class="form-error" role="alert"></div>
          <button type="submit" class="btn btn-green">Загрузить и опубликовать</button>
        </form>` : '<p class="muted">Подготовьте файл заранее. Опубликовать его можно после окончания теста.</p>'}
    </section>`;
  }
  async function loadCenterTrialParticipants(panel) {
    const id = Number(panel.dataset.trial);
    const trial = db.trials.find(t => t.id === id);
    let data;
    try { data = await api(`center/trial-tests/${id}/participants/`); }
    catch (error) {
      if (panel.isConnected) panel.innerHTML = `<p role="alert">${escape(error.message)}</p>${button('retry', 'Повторить')}`;
      return;
    }
    if (!panel.isConnected) return;
    centerTrialState = {trial, participants: data.participants, closed: data.closed};
    const count = data.participants.length;
    const published = data.participants.filter(p => p.result).length;
    panel.innerHTML = `<div class="row-between"><h2>Участники</h2><span class="muted">
      <span>Подтверждено:</span> ${count} · <span>Опубликовано результатов:</span> ${published}</span></div>
      ${published ? '' : `<details class="trial-format-editor"><summary>Настроить формат результата</summary>
        <form id="center-trial-format-form" data-id="${id}"><div class="form-grid">${trialFormatFields(trial)}</div>
        <div class="form-error" role="alert"></div><button class="btn btn-small btn-outline" type="submit">Сохранить формат</button></form></details>`}
      ${data.closed ? '' : '<p class="notice">Отметить посещаемость и опубликовать результаты можно после окончания теста.</p>'}
      ${count ? centerTrialSpreadsheet(id, data.closed) : ''}
      ${count ? data.participants.map(participant => centerTrialParticipantRow(participant, data.closed)).join('')
        : '<p class="muted">Подтверждённых записей пока нет.</p>'}`;
  }
  function centerTrialParticipantRow(participant, closed) {
    const attrs = `data-id="${Number(participant.id)}"`;
    const status = {registered: 'Посещаемость не отмечена', attended: 'Пришёл', missed: 'Не пришёл'}[participant.status];
    let actions = '';
    if (closed && participant.result) actions = button('center-trial-result', 'Изменить результат', attrs);
    else if (closed) {
      if (participant.status !== 'attended') actions += button('center-trial-attended', 'Пришёл', attrs);
      if (participant.status !== 'missed') {
        actions += button('center-trial-missed', 'Не пришёл', attrs)
          + button('center-trial-result', 'Ввести результат', attrs, 'btn-green');
      }
    }
    return `<article class="application-row trial-participant"><div>
      <h3 translate="no">${escape(participant.name)}</h3>
      ${badge(participant.status, participant.result ? 'Результат опубликован' : status)}
      ${trialResultDetails(participant.result)}
      </div><div class="application-actions">${actions}</div></article>`;
  }
  function centerTrialResultModal(id) {
    requireRole('center');
    const participant = centerTrialState?.participants.find(item => item.id === Number(id));
    const trial = centerTrialState?.trial;
    if (!participant || !trial || !centerTrialState.closed || participant.status === 'missed') {
      throw new Error('Для этой записи результат недоступен.');
    }
    const result = participant.result;
    const general = trial.resultFormat === 'general';
    const scoreField = (name, label, current) => `<label>${escape(label)}<input name="${name}"
      type="number" min="0" max="1000" step="1" required inputmode="numeric" value="${current ?? ''}"></label>`;
    openModal(`<h2 id="modal-title">Результат теста</h2><p translate="no">${escape(participant.name)} · ${escape(trial.title)}</p>
      <form id="center-trial-outcome-form" data-id="${Number(id)}" data-format="${trial.resultFormat}">
      <div class="form-grid">${general ? generalTrialSections.map(([key, label]) =>
        scoreField(key, label, result?.sectionScores?.[key])).join('')
        : scoreField('score', trial.subject || 'Балл за тест', result?.score)}</div>
      ${general ? `<p class="trial-score-preview"><strong>Общий балл</strong> <output>${escape(result?.totalScore ?? '—')}</output></p>` : ''}
      <label>Комментарий: что подтянуть<textarea name="feedback" maxlength="3000" placeholder="Можно разбить рекомендации по разделам">${escape(result?.feedback || '')}</textarea></label>
      <div class="form-error" role="alert"></div><div class="form-actions"><button type="submit" class="btn btn-green">Опубликовать</button></div>
      </form>`, general);
  }
  async function saveCenterTrialOutcome(id, payload) {
    requireRole('center');
    const trialId = centerTrialState?.trial.id;
    if (!trialId) throw new Error('Откройте список участников теста.');
    await mutate(`center/trial-tests/${trialId}/participants/${Number(id)}/outcome/`, 'POST', payload);
  }
  function updateTrialScorePreview(form) {
    const fields = generalTrialSections.map(([key]) => form.elements[key]);
    const total = fields.every(field => field.value !== '' && field.validity.valid)
      ? fields.reduce((sum, field) => sum + Number(field.value), 0) : '—';
    form.querySelector('output').value = total;
  }
  function attendancePage(courses, applications) {
    const groups = courses.flatMap(item => item.cohorts.map(group => [group.id, `${item.title} · ${group.name}`]));
    const selected = current.params.get('cohort');
    if (selected) {
      const group = groups.find(([id]) => id === Number(selected));
      if (!group) return notFound();
      return `<a class="text-link" href="#/dashboard/center/students">← Ученики</a>
        ${dashTitle('Журнал посещаемости', escape(group[1]))}
        <section id="course-attendance" class="panel" data-cohort="${group[0]}">
          <p role="status">Загружаем посещаемость…</p>
        </section>`;
    }
    return dashTitle('Твои ученики', 'В списке только принятые заявки этого центра.')
      + (groups.length ? `<section class="panel"><h2>Посещаемость занятий</h2>
        <form id="attendance-cohort" class="lesson-picker">
          <label>Курс и поток<select name="cohort" required>${optionList(groups, '', 'Выберите поток')}</select></label>
          <button type="submit" class="btn btn-green">Открыть журнал</button>
        </form></section>` : '')
      + `<div class="panel">${table(['Ученик', 'Телефон', 'Курс и поток', 'Дата заявки'], applications.filter(a => a.status === 'accepted').map(a =>
        `<tr><td>${escape(a.name)}</td><td>${escape(a.phone)}</td><td>${escape(course(a.courseId)?.title)}<br>
        <span class="muted">${escape(ORT.findCohort(db, a.cohortId)?.cohort.name)}</span></td><td>${date(a.created)}</td></tr>`))}</div>`;
  }
  const attendancePath = (cohort, day, start) => '/dashboard/center/students?' + new URLSearchParams(
    day ? {cohort, date: day, start_time: start} : {cohort});
  async function loadAttendance(panel) {
    const params = new URLSearchParams();
    for (const field of ['date', 'start_time']) {
      if (current.params.get(field)) params.set(field, current.params.get(field));
    }
    try {
      const data = await api(`center/cohorts/${Number(panel.dataset.cohort)}/attendance/?${params}`);
      if (panel.isConnected) renderAttendance(panel, data);
    } catch (error) {
      if (panel.isConnected) panel.innerHTML = `<p role="alert">${escape(error.message)}</p>${button('retry', 'Повторить')}`;
    }
  }
  function renderAttendance(panel, data) {
    const marks = [['unmarked', 'Без отметки'], ['attended', 'Присутствовал'], ['missed', 'Не присутствовал']];
    panel.innerHTML = `<form id="attendance-date" class="lesson-picker" data-cohort="${panel.dataset.cohort}">
      <label>Дата занятия<input type="date" name="date" required max="${escape(data.today)}" value="${escape(data.date)}"></label>
      <label>Время начала<input type="time" name="start_time" required value="${escape(data.startTime)}"></label>
      <button type="submit" class="btn btn-outline">Открыть занятие</button>
    </form>
    ${data.lessons.length ? `<details class="lesson-history"><summary>Последние занятия</summary><div>
      ${data.lessons.map(lesson => `<a class="btn btn-small btn-outline" href="#${escape(attendancePath(panel.dataset.cohort, lesson.date, lesson.startTime))}">
        ${date(lesson.date)} · ${escape(lesson.startTime)}</a>`).join('')}
    </div></details>` : ''}
    ${data.available && data.canSave ? `<form id="attendance-marks" data-date="${escape(data.date)}" data-start="${escape(data.startTime)}">
      <div class="lesson-picker"><label>Длительность в минутах
        <input name="duration_minutes" type="number" inputmode="numeric" min="1" max="1440" required
          value="${escape(data.durationMinutes)}" data-original="${data.saved ? escape(data.durationMinutes) : ''}">
      </label></div>
      ${data.students.length ? `<div class="lesson-students">${data.students.map(student => `<label><span translate="no">${escape(student.name)}</span>
        <select name="student-${student.id}" data-application="${student.id}" data-original="${student.status}">
          ${marks.map(([status, label]) => `<option value="${status}" ${status === student.status ? 'selected' : ''}>${label}</option>`).join('')}
        </select></label>`).join('')}</div>` : '<p class="muted">В этот поток пока никто не зачислен.</p>'}
      <div class="form-error" role="alert"></div><button class="btn btn-green" type="submit">Сохранить посещаемость</button>
    </form>` : `<p class="notice">${data.canSave ? 'Выберите дату и время занятия в пределах обучения потока.' : 'Отметки доступны после одобрения центра.'}</p>`}`;
  }
  function centerDashboard(tab) {
    const c = center(session.centerId);
    if (!c) {
      return dashboardShell('center', 'profile', dashTitle('Профиль центра', 'Заполните профиль центра для проверки администратором.')
        + profileForm(true));
    }
    const courses = db.courses.filter(x => x.centerId === c.id), applications = db.applications.filter(a => a.centerId === c.id).slice().reverse();
    let body = '';
    const needsAddress = c.status === 'pending' && !c.address;
    const verifyNote = needsAddress
      ? '<p class="notice warning"><a href="#/dashboard/center/profile">Заполните профиль центра для проверки администратором.</a></p>'
      : c.status !== 'approved' ? `<p class="notice warning">${c.status === 'pending' ? 'Профиль центра на проверке.' : 'Профиль центра отклонён.'} Курсы появятся в публичном каталоге после одобрения центра и курса администратором.</p>` : '';
    if (tab === 'profile' && needsAddress) return dashboardShell('center', tab, profileForm(true));
    if (tab === 'profile') body = verifyNote + centerProfileHeader(c, true) + centerGalleryEditor(c);
    else if (tab === 'courses') body = dashTitle('Курсы и потоки', 'Программы, расписание и набор в группы.', button('course-form', '+ Создать курс', '', 'btn-green')) + verifyNote + (courses.length ? courses.map(item => `<section class="panel"><div class="row-between"><h2>${escape(item.title)}</h2>${badge(item.moderation, item.moderation === 'pending' ? 'На модерации' : undefined)}</div><p class="muted">${escape(item.subject)}</p>${table(['Поток', 'Условия', 'Места', 'Статус', 'Действия'], item.cohorts.map(g => `<tr><td><strong>${escape(g.name)}</strong>${escape(g.schedule)}<br><small>Преподаватели: ${escape((g.teachers || []).map(t => t.name).join(', ') || g.teacher)}</small></td><td>${money(ORT.price(g))}<br>${escape(g.language)} · ${ORT.formats[g.format]}</td><td>${g.enrolled} / ${g.capacity}</td><td>${badge(g.status)}</td><td>${button('cohort-form', 'Изменить', `data-course="${item.id}" data-id="${g.id}"`)}${button('toggle-cohort', g.status === 'open' ? 'Закрыть набор' : 'Открыть набор', `data-id="${g.id}"`)}</td></tr>`))}<div class="form-actions">${button('cohort-form', '+ Добавить поток', `data-course="${item.id}"`, 'btn-soft')}${button('course-edit', 'Редактировать программу', `data-id="${item.id}"`)}</div></section>`).join('') : empty('Создай первую программу', 'Добавь курс и поток, затем отправь на модерацию.', '#/dashboard/center/courses', 'К управлению курсами'));
    else if (tab === 'teachers') body = dashTitle('Преподаватели', 'Команда центра и предметы, которые она ведёт.', button('teacher-form', '+ Добавить преподавателя', '', 'btn-green')) + (db.teachers.length ? `<section class="panel">${table(['Преподаватель', 'Предметы', 'Стаж', 'Описание', 'Действия'], db.teachers.map(t => `<tr><td><strong>${escape(t.name)}</strong></td><td>${escape((t.subjects || []).join(', '))}</td><td>${t.experience} лет</td><td>${escape(t.description || '—')}</td><td>${button('teacher-form', 'Изменить', `data-id="${t.id}"`)}</td></tr>`))}</section>` : empty('Добавьте первого преподавателя', 'Укажите предметы, стаж и краткое описание. Затем его можно будет выбрать для потока.', '#/dashboard/center/teachers', 'Преподаватели'));
    else if (tab === 'students') body = attendancePage(courses, applications);
    else if (tab === 'tests') body = current.params.has('trial')
      ? centerTrialPage(c, current.params.get('trial')) : centerTrialList(c) + verifyNote;
    else if (tab === 'overview') {
      body = dashTitle('Обзор центра «' + escape(c.name) + '»', 'Заявки, посещаемость и оплаты.') + verifyNote
        + centerOverview(c, courses, applications);
    } else {
      body = dashTitle('Заявки абитуриентов', 'Записи на курсы вашего центра.') + verifyNote;
      body += applications.length ? `<section class="panel"><h2>Все заявки</h2>${applications.map(a => applicationRow(a, true)).join('')}</section>`
        : empty('Заявок пока нет', 'Здесь появятся записи на потоки вашего центра.', '#/dashboard/center/courses', 'Курсы и потоки');
    }
    return dashboardShell('center', tab, body);
  }
  const ledgerLabels = {
    status: {pending: 'Ожидает оплаты', succeeded: 'Оплачено', failed: 'Ошибка оплаты'},
    method: {online: 'Онлайн', cash: 'Наличные'},
    purpose: {booking: 'Бронь', balance: 'Оплата курса', trial: 'Пробный тест'},
    environment: {test: 'Тестовый Stripe', live: 'Рабочий Stripe'},
  };
  function adminPaymentsPage() {
    const select = (field, label) => `<label>${label}<select name="${field}">
      ${optionList(Object.entries(ledgerLabels[field]), current.params.get(field))}</select></label>`;
    return dashTitle('Реестр платежей', 'Бронь, остаток курса и оплата пробных тестов.')
      + `<form id="payment-ledger-filter" class="panel ledger-filters">
        <label class="ledger-query">Поиск<input name="q" type="search" maxlength="150"
          placeholder="Номер платежа, ученик, курс или центр" value="${escape(current.params.get('q'))}"></label>
        ${select('status', 'Статус')}${select('method', 'Способ оплаты')}
        ${select('purpose', 'Назначение')}${select('environment', 'Режим Stripe')}
        <div class="form-actions"><button class="btn btn-green" type="submit">Найти</button>
          <a class="btn btn-outline" href="#/dashboard/admin/payments">Сбросить</a></div>
      </form>
      <section class="panel" id="payment-ledger" aria-label="Платежи"><p role="status">Загружаем платежи…</p></section>`;
  }
  function paymentLedgerPath(values, page = 1) {
    const params = new URLSearchParams();
    for (const field of ['q', ...Object.keys(ledgerLabels)]) {
      if (values[field]?.trim()) params.set(field, values[field].trim());
    }
    if (page !== 1) params.set('page', page);
    return '/dashboard/admin/payments' + (params.size ? '?' + params : '');
  }
  async function loadAdminPayments(panel) {
    const values = Object.fromEntries(current.params);
    const params = paymentLedgerPath(values, values.page ? Number(values.page) : 1).split('?')[1] || '';
    let data;
    try { data = await api('admin/payments/' + (params ? '?' + params : '')); }
    catch (error) {
      if (panel.isConnected) panel.innerHTML = `<p role="alert">${escape(error.message)}</p>${button('retry', 'Повторить')}`;
      return;
    }
    if (!panel.isConnected) return;
    const pageLink = (label, page) => `<a class="btn btn-small btn-outline" href="#${escape(paymentLedgerPath(values, page))}">${label}</a>`;
    const time = timestamp => date(timestamp, {year: 'numeric', hour: '2-digit', minute: '2-digit'});
    panel.innerHTML = data.payments.length ? `<p class="muted"><span>Найдено платежей:</span> ${data.total}</p>
      ${data.payments.map(payment => {
        const channel = [ledgerLabels.method[payment.method], ledgerLabels.environment[payment.environment]].filter(Boolean).join(' · ');
        const amount = payment.currency.toUpperCase() === 'KGS' ? money(payment.amount)
          : new Intl.NumberFormat(window.BagytPreferences?.locale || 'ru-RU').format(payment.amount) + ' ' + payment.currency;
        return `<article class="ledger-entry">
          <div><small class="muted">№ ${payment.id} · ${escape(time(payment.createdAt))}</small>
            <h3 translate="no">${escape(payment.title)}</h3><p class="muted" translate="no">${escape(payment.center)} · ${escape(payment.payer)}</p></div>
          <div><span>${escape(ledgerLabels.purpose[payment.purpose])}</span><p class="muted">${escape(channel)}</p>
            ${payment.recordedBy ? `<small class="muted"><span>Отметил:</span> <span translate="no">${escape(payment.recordedBy)}</span></small>` : ''}</div>
          <div class="ledger-amount"><strong>${escape(amount)}</strong>
            <span class="badge ledger-${escape(payment.status)}">${escape(ledgerLabels.status[payment.status])}</span>
            ${payment.paidAt ? `<small class="muted">${escape(time(payment.paidAt))}</small>` : ''}</div>
        </article>`;
      }).join('')}
      ${data.pages > 1 ? `<div class="ledger-pages">
        ${data.page > 1 ? pageLink('Назад', data.page - 1) : ''}
        <span>${data.page} / ${data.pages}</span>
        ${data.page < data.pages ? pageLink('Далее', data.page + 1) : ''}
      </div>` : ''}` : '<p class="muted">Платежи не найдены.</p>';
  }
  function adminUsersPage() {
    return dashTitle('Пользователи', 'Управление доступом абитуриентов и представителей центров.')
      + `<form id="admin-users-filter" class="panel results-query">
          <input name="q" type="search" maxlength="150" aria-label="Поиск пользователей"
            placeholder="Имя, почта или телефон" value="${escape(current.params.get('q'))}">
          <button class="btn btn-green" type="submit">Найти</button>
        </form>
        <div id="admin-users-list" class="panel admin-users"><p role="status">Загружаем пользователей…</p></div>`;
  }
  function adminUsersQuery(query, page = 1) {
    const params = new URLSearchParams();
    if (query) params.set('q', query.trim());
    if (page > 1) params.set('page', page);
    return params.size ? '?' + params : '';
  }
  async function loadAdminUsers(panel) {
    const query = current.params.get('q') || '';
    const page = Number(current.params.get('page')) || 1;
    let data;
    try { data = await api('admin/users/' + adminUsersQuery(query, page)); }
    catch (error) {
      if (panel.isConnected) panel.innerHTML = `<p role="alert">${escape(error.message)}</p>${button('retry', 'Повторить')}`;
      return;
    }
    if (!panel.isConnected) return;
    const rows = data.users.map(account => `<tr>
      <td class="admin-user-name"><strong translate="no">${escape(account.name)}</strong></td>
      <td class="admin-user-contacts" translate="no">${[account.email, account.phone].filter(Boolean).map(escape).join('<br>')}</td>
      <td class="admin-user-role">${roleName(account.role || 'student')}</td>
      <td class="admin-user-status">${badge(account.blocked ? 'blocked' : 'approved', account.blocked ? 'Заблокирован' : 'Активен')}</td>
      <td class="admin-user-action">${account.role !== 'admin'
        ? button('block-user', account.blocked ? 'Разблокировать' : 'Заблокировать',
          `data-id="${escape(account.id)}" data-access="${account.blocked ? 'unblock' : 'block'}"`)
        : '—'}</td>
    </tr>`);
    const pageLink = (label, number) =>
      `<a class="btn btn-small btn-outline" href="#/dashboard/admin/users${escape(adminUsersQuery(query, number))}">${label}</a>`;
    panel.innerHTML = `<p class="muted"><span>Найдено пользователей:</span> ${data.total}</p>
      ${table(['Пользователь', 'Контакты', 'Роль', 'Доступ', 'Действия'], rows)}
      ${data.pages > 1 ? `<div class="ledger-pages">
        ${data.page > 1 ? pageLink('Назад', data.page - 1) : ''}
        <span>${data.page} / ${data.pages}</span>
        ${data.page < data.pages ? pageLink('Далее', data.page + 1) : ''}
      </div>` : ''}`;
  }
  function adminDashboard(tab) {
    if (tab === 'payments') return dashboardShell('admin', tab, adminPaymentsPage());
    let body = '';
    if (tab === 'centers') body = dashTitle('Проверка центров', 'Публикация профилей после проверки администратором.') + `<div class="panel">${table(['Центр', 'Контакты', 'Статус', 'Решение'], db.centers.map(c => `<tr><td><strong>${escape(c.name)}</strong>${escape(c.city)}, ${escape(c.address)}</td><td>${escape(c.phone)}</td><td>${badge(c.status, c.status === 'approved' ? 'Подтверждён' : c.status === 'pending' ? 'На проверке' : 'Отклонён')}</td><td>${c.status !== 'approved' ? button('moderate', 'Подтвердить', `data-kind="centers" data-id="${c.id}" data-status="approved"`, 'btn-green') : ''}${c.status !== 'rejected' ? button('moderate', 'Отклонить', `data-kind="centers" data-id="${c.id}" data-status="rejected"`, 'btn-danger') : ''}</td></tr>`))}</div>`;
    else if (tab === 'courses') body = dashTitle('Модерация курсов', 'В каталог попадают только одобренные программы подтверждённых центров.') + `<div class="panel">${table(['Программа', 'Центр', 'Статус', 'Решение'], db.courses.map(c => `<tr><td><strong>${escape(c.title)}</strong>${escape(c.description)}<br><small>${escape(c.program.join(' · '))}</small></td><td>${escape(center(c.centerId)?.name)}</td><td>${badge(c.moderation, c.moderation === 'pending' ? 'На модерации' : undefined)}</td><td>${c.moderation !== 'approved' ? button('moderate', 'Одобрить', `data-kind="courses" data-id="${c.id}" data-status="approved"`, 'btn-green') : ''}${c.moderation !== 'rejected' ? button('moderate', 'Отклонить', `data-kind="courses" data-id="${c.id}" data-status="rejected"`, 'btn-danger') : ''}</td></tr>`))}</div>`;
    else if (tab === 'reviews') body = dashTitle('Модерация отзывов', 'Отзывы привязаны к принятым заявкам абитуриентов.') + `<div class="panel">${table(['Автор и курс', 'Отзыв', 'Статус', 'Решение'], db.reviews.map(r => `<tr><td><strong>${escape(r.name)}</strong>${escape(course(r.courseId)?.title)}</td><td><span class="star">${'★'.repeat(r.rating)}</span><br>${escape(r.text)}</td><td>${badge(r.status, r.status === 'pending' ? 'На модерации' : undefined)}</td><td>${r.status !== 'approved' ? button('moderate', 'Опубликовать', `data-kind="reviews" data-id="${escape(r.id)}" data-status="approved"`, 'btn-green') : ''}${r.status !== 'rejected' ? button('moderate', 'Отклонить', `data-kind="reviews" data-id="${escape(r.id)}" data-status="rejected"`, 'btn-danger') : ''}</td></tr>`))}</div>`;
    else if (tab === 'users') body = adminUsersPage();
    else if (tab === 'categories') body = dashTitle('Категории', 'Направления подготовки для фильтров и новых курсов.') + `<div class="panel"><form id="category-form" class="results-query"><input name="name" required maxlength="80" placeholder="Название категории" aria-label="Название категории"><button class="btn btn-green" type="submit">Добавить</button></form>${table(['Направление', 'Курсов', 'Действия'], db.categories.map((name, index) => `<tr><td>${escape(name)}</td><td>${db.courses.filter(c => c.subject === name).length}</td><td>${button('remove-category', 'Удалить', `data-index="${index}" ${db.courses.some(c => c.subject === name) ? 'disabled title="Категория используется курсами"' : ''}`)}</td></tr>`))}</div>`;
    else if (tab === 'logs') body = dashTitle('Журнал действий', 'Последние 150 событий платформы.') + `<div class="panel">${table(['Время', 'Кто', 'Действие', 'Объект'], db.logs.map(l => `<tr><td>${date(l.date, { hour: '2-digit', minute: '2-digit' })}</td><td>${escape(l.actor)}</td><td>${escape(l.action)}</td><td>${escape(l.details)}</td></tr>`))}</div>`;
    else {
      const pending = db.centers.filter(c => c.status === 'pending').length + db.courses.filter(c => c.moderation === 'pending').length + db.reviews.filter(r => r.status === 'pending').length;
      body = dashTitle('Платформа в цифрах', 'Актуальные данные платформы.') + stats([['Ожидает модерации', pending], ['Заявок на курсы', db.applications.length], ['Пользователей', db.userCount ?? db.users.length]]) + `<div class="panel"><h2>Что требует внимания</h2>${table(['Раздел', 'Ожидает', 'Перейти'], [['Центры', db.centers.filter(c => c.status === 'pending').length, 'centers'], ['Курсы', db.courses.filter(c => c.moderation === 'pending').length, 'courses'], ['Отзывы', db.reviews.filter(c => c.status === 'pending').length, 'reviews']].map(([label, count, link]) => `<tr><td>${label}</td><td>${count}</td><td><a class="text-link" href="#/dashboard/admin/${link}">Открыть ↗</a></td></tr>`))}</div><div class="panel"><h2>Заявки по последним 7 дням</h2><div class="chart" role="img" aria-label="Количество поданных заявок за последние семь дней">${Array.from({ length: 7 }, (_, i) => { const day = new Date(); day.setDate(day.getDate() - 6 + i); const key = day.toLocaleDateString('sv-SE', { timeZone: 'Asia/Bishkek' }); const count = db.applications.filter(a => a.created.slice(0, 10) === key).length; const max = Math.max(1, db.applications.length); return `<div><span>${count}</span><i style="height:${Math.max(3, count / max * 85)}px"></i><span>${day.getDate()}.${String(day.getMonth() + 1).padStart(2, '0')}</span></div>`; }).join('')}</div></div><p class="notice">Роли и принадлежность объектов проверяются сервером. Все действия сохраняются в журнале.</p>`;
    }
    return dashboardShell('admin', tab, body);
  }
  function dashboard(role, tab = 'overview') {
    if (!['student', 'center', 'admin'].includes(role)) return notFound();
    if (!session || session.role !== role || !user() || user().blocked) return `<div class="container section">${empty('Это твой рабочий кабинет', 'Войдите в аккаунт нужной роли, чтобы продолжить.', '#/', 'На главную')}<div class="text-center spacer-top">${button('workspace', 'Войти: ' + roleName(role), `data-role="${role}"`, 'btn-green')}</div></div>`;
    const allowed = { student: ['overview', 'applications', 'tests', 'cards', 'profile', 'notifications'], center: ['overview', 'courses', 'teachers', 'applications', 'students', 'tests', 'profile', 'notifications'], admin: ['overview', 'centers', 'courses', 'reviews', 'users', 'payments', 'categories', 'logs', 'profile', 'notifications'] };
    if (!allowed[role].includes(tab)) return notFound();
    if (tab === 'notifications') return dashboardShell(role, tab, notificationsPage());
    if (role === 'admin' && tab === 'profile') return dashboardShell(role, tab, dashTitle('Безопасность аккаунта', 'Изменение пароля администратора.') + passwordForm());
    return role === 'student' ? studentDashboard(tab) : role === 'center' ? centerDashboard(tab) : adminDashboard(tab);
  }
  function notFound() { return `<div class="container section">${empty('Здесь пока нет страницы', 'Возможно, ссылка устарела или курс ещё не опубликован.', '#/catalog', 'Открыть каталог')}</div>`; }
  function updateTabbar() {
    const tab = (current.path === '/favorites' || current.params.has('favorites')) ? 'favorites' : current.path === '/' ? 'home' : current.path.startsWith('/dashboard') ? 'account' : (current.path.match(/^\/(catalog|course|centers?|trials)/) || [])[1];
    const active = tab === 'course' ? 'catalog' : tab === 'center' ? 'centers' : tab;
    document.querySelectorAll('[data-tab]').forEach(item => { const on = item.dataset.tab === active; item.classList.toggle('active', on); if (on) item.setAttribute('aria-current', 'page'); else item.removeAttribute('aria-current'); });
    const label = $('#tab-account-label'); if (label) label.textContent = session ? (session.role === 'student' ? 'Профиль' : roleName(session.role)) : 'Войти';
    const count = $('#tab-favorite-count'); if (count) count.textContent = (db.favorites.length + (db.favoriteCenters || []).length) || '';
  }
  let bookObserver;
  function watchBookBar() {
    bookObserver?.disconnect(); document.body.classList.remove('book-bar-visible');
    const bar = $('.mobile-book-bar'), target = $('.booking-panel [data-action="book"]');
    if (!bar || !target || !('IntersectionObserver' in window)) return;
    bookObserver = new IntersectionObserver(([entry]) => { const show = !entry.isIntersecting && entry.boundingClientRect.top < 0; bar.classList.toggle('visible', show); bar.setAttribute('aria-hidden', String(!show)); bar.querySelector('button').tabIndex = show ? 0 : -1; document.body.classList.toggle('book-bar-visible', show); });
    bookObserver.observe(target);
  }
  function closeNavigation() {
    $('#navigation').classList.remove('open');
    const toggle = $('.menu-toggle');
    toggle.setAttribute('aria-expanded', 'false');
    toggle.setAttribute('aria-label', 'Открыть меню');
  }
  matchMedia('(max-width: 850px)').addEventListener('change', closeNavigation);
  function scheduleTrialResultRefresh() {
    clearTimeout(trialResultTimer);
    if (session?.role !== 'student' || !db.trialRegistrations.length
        || !['/dashboard/student/tests', '/dashboard/student/profile', '/dashboard/student/overview'].includes(current.path)) return;
    const page = location.hash;
    const userId = session.userId;
    trialResultTimer = setTimeout(async () => {
      if (location.hash !== page || session?.userId !== userId) return;
      if (document.hidden || $('#modal').open) { scheduleTrialResultRefresh(); return; }
      const ticket = refreshTicket;
      try {
        const {outcomes} = await api('me/trial-results/');
        if (location.hash !== page || session?.userId !== userId || refreshTicket !== ticket) return;
        const byId = new Map(outcomes.map(outcome => [outcome.id, outcome]));
        const changed = db.trialRegistrations.some(registration => {
          const outcome = byId.get(registration.id);
          return outcome && (outcome.status !== registration.status || outcome.result?.publishedAt !== registration.result?.publishedAt);
        });
        if (changed && !$('#modal').open) { await refresh(); return; }
      } catch {}
      scheduleTrialResultRefresh();
    }, 8000);
  }
  function scheduleTrialClock() {
    clearTimeout(trialClock);
    const studentTests = current.path === '/dashboard/student/tests' && session?.role === 'student';
    const centerTests = current.path === '/dashboard/center/tests' && session?.role === 'center';
    if (!studentTests && !centerTests) return;
    const now = serverNow();
    const boundaries = (studentTests
      ? db.trialRegistrations.filter(r => ['registered', 'pending_payment'].includes(r.status)).flatMap(r => {
          const trial = db.trials.find(t => t.id === r.testId);
          if (!trial) return [];
          const starts = Date.parse(trial.date);
          return r.status === 'registered' ? [starts, trialEnd(trial)] : [starts];
        })
      : db.trials.filter(t => t.centerId === session.centerId).map(trialEnd)).filter(time => time > now);
    const page = location.hash;
    if (!boundaries.length) return;
    const update = () => {
      if (location.hash !== page) return;
      if ($('#modal').open || $('#navigation').classList.contains('open')) trialClock = setTimeout(update, 1500);
      else render();
    };
    trialClock = setTimeout(update, Math.min(Math.min(...boundaries) - now + 50, 2147483647));
  }
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && $('#navigation').classList.contains('open')) {
      closeNavigation();
      $('.menu-toggle').focus();
    }
  });
  function render() {
    const hash = location.hash.slice(1) || '/';
    const [path, query = ''] = hash.split('?'); current = { path, params: new URLSearchParams(query) };
    const parts = path.split('/').filter(Boolean);
    let html, title = 'Твой путь к ОРТ';
    if (!parts.length) html = home();
    else if (parts[0] === 'favorites' || (parts[0] === 'catalog' && current.params.has('favorites'))) { html = favoritesPage(); title = 'Избранное'; }
    else if (parts[0] === 'catalog') { html = catalog(); title = 'Каталог курсов'; }
    else if (parts[0] === 'course') { html = coursePage(parts[1]); title = course(parts[1])?.title || 'Курс'; }
    else if (parts[0] === 'centers' || parts[0] === 'center') { html = centersPage(parts[1]); title = center(parts[1])?.name || 'Учебные центры'; }
    else if (parts[0] === 'trials') { html = trialsPage(); title = 'Пробные тесты'; }
    else if (parts[0] === 'guide') { html = catalog(); title = 'Каталог курсов'; }
    else if (parts[0] === 'dashboard') { html = dashboard(parts[1], parts[2]); title = 'Личный кабинет'; }
    else html = notFound();
    $('#main').innerHTML = html; document.title = title + ' — Багыт'; updateHeader();
    if ($('#cards-panel')) loadCards();
    const participants = $('#center-trial-participants');
    centerTrialState = null;
    if (participants) loadCenterTrialParticipants(participants);
    const attendance = $('#course-attendance');
    if (attendance) loadAttendance(attendance);
    const ledger = $('#payment-ledger');
    if (ledger) loadAdminPayments(ledger);
    const userList = $('#admin-users-list');
    if (userList) loadAdminUsers(userList);
    updateTabbar(); watchBookBar(); scheduleTrialClock(); scheduleTrialResultRefresh();
    closeNavigation();
  }


  function authModal(role = 'student', register = false) {
    authRole = role;
    const callback = afterLogin;
    openModal(`<span class="eyebrow">ТВОЙ КУРС НАЧИНАЕТСЯ ЗДЕСЬ</span><h2 id="modal-title">${register ? 'Создать аккаунт' : 'Войти в аккаунт'}</h2><p>${register ? 'Выберите роль и заполните данные. Новый центр проходит проверку администратора.' : 'Введите почту и пароль. Кабинет откроется в соответствии с вашей ролью.'}</p><form id="auth-form" data-register="${register}">${register ? `<fieldset class="role-picker"><legend>Я регистрируюсь как</legend><label><input type="radio" name="role" value="student" ${role !== 'center' ? 'checked' : ''}>Абитуриент</label><label><input type="radio" name="role" value="center" ${role === 'center' ? 'checked' : ''}>Учебный центр</label></fieldset><label>Имя и фамилия / название центра<input name="name" autocomplete="name" required maxlength="150"></label><label>Телефон<input name="phone" type="tel" autocomplete="tel" required pattern="[+0-9 ()-]{9,20}" placeholder="+996 555 123 456"></label>` : ''}<label>Электронная почта<input name="email" type="email" autocomplete="email" required maxlength="254" placeholder="name@example.com"></label><label>Пароль<input name="password" type="password" autocomplete="${register ? 'new-password' : 'current-password'}" required ${register ? 'minlength="10"' : ''} maxlength="128"></label>${register ? '<label>Повторите пароль<input name="password2" type="password" autocomplete="new-password" minlength="10" maxlength="128" required></label><p class="filter-caption">Пароль — не менее 10 символов. Не используйте распространённые слова и свою почту.</p>' : '<button type="button" class="text-link auth-forgot" data-action="forgot-password">Забыли пароль?</button>'}<div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">${register ? 'Зарегистрироваться' : 'Войти'}</button></form>${db?.googleAuth ? googleButton(register) : ''}<div class="text-center spacer-top"><button class="text-link" data-action="auth-mode" data-register="${!register}" data-role="${role}">${register ? 'Уже есть аккаунт? Войти' : 'Нет аккаунта? Зарегистрироваться'}</button></div>`);
    afterLogin = callback;
  }

  const GOOGLE_LABEL = 'Продолжить с Google';
  const GOOGLE_MESSAGES = {
    'google-ok': 'Вы вошли через Google.',
    'google-cancelled': 'Вход через Google отменён.',
    'google-unverified': 'Google не подтвердил эту почту. Войдите по почте и паролю или выберите другой аккаунт Google.',
    'google-use-password': 'Аккаунт с этой почтой уже есть. Войдите по почте и паролю.',
    'google-conflict': 'Этот аккаунт уже связан с другим аккаунтом Google. Войдите по почте и паролю.',
    'google-blocked': 'Доступ к аккаунту заблокирован.',
    'google-expired': 'Время входа через Google истекло. Попробуйте ещё раз.',
    'google-error': 'Не удалось войти через Google. Попробуйте ещё раз или войдите по почте и паролю.'
  };
  function googleButton(register) {
    return `<div class="auth-divider" aria-hidden="true"><span>или</span></div><button type="button" class="btn btn-google btn-wide" data-action="google-auth" data-register="${register}"><svg viewBox="0 0 48 48" width="18" height="18" aria-hidden="true" focusable="false"><path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/><path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/><path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/><path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg><span>${GOOGLE_LABEL}</span></button><div class="form-error google-error" role="alert"></div>`;
  }
  async function startGoogleAuth(element) {
    if (element.dataset.redirecting) return;
    const register = element.dataset.register === 'true';
    const role = register ? ($('#auth-form [name="role"]:checked')?.value || authRole) : 'student';
    const label = element.querySelector('span'), box = $('.google-error');
    if (box) box.textContent = '';
    label.textContent = 'Переходим в Google…'; element.setAttribute('aria-busy', 'true');
    try {
      const result = await api('auth/google/start/', 'POST', { intent: register ? 'register' : 'login', role });
      if (!result.url || !result.url.startsWith('https://accounts.google.com/')) throw new Error(GOOGLE_MESSAGES['google-error']);
      element.dataset.redirecting = '1';
      location.assign(result.url);
    } catch (error) {
      label.textContent = GOOGLE_LABEL; element.removeAttribute('aria-busy');
      if (box) box.textContent = error.message; else toast(error.message);
    }
  }
  function googleAuthNotice() {
    const code = new URLSearchParams(location.search).get('auth');
    if (!code) return;
    history.replaceState(null, '', location.pathname + location.hash);
    toast(GOOGLE_MESSAGES[code] || GOOGLE_MESSAGES['google-error']);
    if (code !== 'google-ok' && code !== 'google-cancelled' && !session) authModal('student');
  }

  function emailCodeModal(email, purpose, message) {
    const verify = purpose === 'verify';
    openModal(`<span class="eyebrow">ВАШ СЛЕДУЮЩИЙ ШАГ К ОРТ</span><h2 id="modal-title">${verify ? 'Подтвердите почту' : 'Восстановление пароля'}</h2><p>${message}<br><strong>${escape(email)}</strong></p><form id="email-code-form" data-purpose="${purpose}"><input type="hidden" name="email" value="${escape(email)}"><label>Код из письма<input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required placeholder="123456"></label><p class="filter-caption code-countdown" role="status" aria-live="polite"></p>${verify ? '<label>Пароль, указанный при регистрации<input name="password" id="verification-password" type="password" autocomplete="new-password" required></label>' : ''}<div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">${verify ? 'Подтвердить почту' : 'Продолжить'}</button></form><div class="text-center spacer-top"><button class="text-link" data-action="${verify ? 'resend-verification' : 'forgot-password'}" data-email="${escape(email)}">${verify ? 'Отправить код ещё раз' : 'Отправить код повторно'}</button></div>`);
    startEmailCodeTimer();
  }

  function resetPasswordModal(email, code) {
    openModal(`<span class="eyebrow">ВАШ АККАУНТ БАГЫТ</span><h2 id="modal-title">Новый пароль</h2><p>Код принят. Придумайте новый пароль и повторите его ниже.</p><form id="reset-password-form"><input type="hidden" name="email" value="${escape(email)}"><input type="hidden" name="code" value="${escape(code)}"><label>Новый пароль<input name="password" type="password" autocomplete="new-password" minlength="10" maxlength="128" required></label><label>Повторите новый пароль<input name="password2" type="password" autocomplete="new-password" minlength="10" maxlength="128" required></label><p class="filter-caption">Не менее 10 символов. Не используйте распространённые слова и свою почту.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Сохранить новый пароль</button></form>`);
  }


  function requireRole(role) {
    if (!session || session.role !== role || !user() || user().blocked) throw new Error('Для этого действия откройте кабинет роли «' + roleName(role) + '».');
  }
  function requireStudent(callback) {
    if (session?.role === 'student' && user() && !user().blocked) return callback();
    afterLogin = callback; authModal('student');
  }
  function bookingModal(cohortId) {
    const found = ORT.findCohort(db, cohortId); if (!found) return;
    const { course: item, cohort: c } = found;
    if (c.status !== 'open' || !ORT.available(c)) return toast('Набор в этот поток закрыт.');
    openModal(`<div class="modal-steps"><span class="active"></span><span></span><span></span></div><span class="eyebrow">ШАГ 1 · ТВОЯ ЗАЯВКА</span><h2 id="modal-title">Первый шаг к цели</h2><p>${escape(item.title)}<br><strong>${escape(c.name)}</strong> · ${escape(c.schedule)}</p><div class="notice">Стоимость курса: ${money(ORT.price(c))}. Бронь после принятия заявки: ${money(c.bookingFeeMode === 'percent' ? ORT.price(c) * c.fee / 100 : c.fee)}. Центр сначала подтвердит заявку, затем бронь можно оплатить онлайн или наличными в центре.</div><form id="booking-form" data-id="${c.id}"><label>Имя и фамилия<input name="name" required maxlength="150" value="${escape(user()?.name)}" autocomplete="name"></label><label>Телефон для связи<input name="phone" type="tel" required pattern="[+0-9 ()-]{9,20}" maxlength="20" value="${escape(user()?.phone)}" autocomplete="tel"></label><label>Комментарий <span class="muted">· необязательно</span><textarea name="comment" maxlength="1000" placeholder="Что важно знать центру?"></textarea></label><label class="card-compare"><input type="checkbox" name="consent" required> Согласен передать контактные данные выбранному центру для рассмотрения заявки</label><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Отправить заявку ↗</button></form>`);
  }


  function successModal(a) {
    openModal(`<div class="success-icon">✓</div><h2 id="modal-title">Заявка отправлена!</h2><p>Учебный центр рассмотрит заявку. Решение и уведомление появятся в кабинете.</p><div class="notice"><strong>${escape(course(a.courseId)?.title || '')}</strong><br>${escape(ORT.findCohort(db, a.cohortId)?.cohort.name || '')}</div><button class="btn btn-green btn-wide" data-action="my-applications">Мои заявки</button>`);
  }

  function reviewModal(applicationId) {
    requireRole('student');
    const a = db.applications.find(a => a.id === applicationId && a.userId === user().id && a.status === 'accepted');
    if (!a || db.reviews.some(r => r.applicationId === a.id)) throw new Error('Отзыв доступен один раз после принятия заявки.');
    openModal(`<span class="eyebrow">ТВОЙ ОПЫТ ПОМОЖЕТ ДРУГИМ</span><h2 id="modal-title">Как тебе курс?</h2><p>${escape(course(a.courseId).title)}</p><form id="review-form" data-id="${escape(a.id)}"><label>Оценка<select name="rating" required>${[5, 4, 3, 2, 1].map(n => `<option value="${n}">${'★'.repeat(n)} · ${n}</option>`).join('')}</select></label><label>Твой отзыв<textarea name="text" required minlength="10" maxlength="2000" placeholder="Что понравилось, а что можно улучшить?"></textarea></label><p class="notice">После проверки отзыв будет опубликован с вашим именем.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Отправить на модерацию ↗</button></form>`);
  }
  function teacherForm(id) {
    requireRole('center');
    const teacher = id ? db.teachers.find(t => t.id === id && t.centerId === session.centerId) : null;
    if (id && !teacher) throw new Error('Преподаватель не найден.');
    openModal(`<span class="eyebrow">КОМАНДА ЦЕНТРА</span><h2 id="modal-title">${teacher ? 'Редактировать преподавателя' : 'Добавить преподавателя'}</h2><form id="teacher-form" data-id="${teacher?.id || ''}"><label>Имя и фамилия<input name="full_name" required maxlength="150" value="${escape(teacher?.name || '')}"></label><label>Стаж преподавания, лет<input name="experience_years" type="number" required min="0" max="60" value="${teacher?.experience ?? 0}"></label><label>Предметы · каждый с новой строки<textarea name="subjects" required maxlength="1000" placeholder="Математика&#10;Физика">${escape((teacher?.subjects || []).join('\n'))}</textarea></label><label>Краткое описание<textarea name="description" maxlength="1000" placeholder="Опыт, подход к занятиям, достижения">${escape(teacher?.description || '')}</textarea></label><div class="form-error" role="alert"></div><div class="form-actions"><button class="btn btn-green" type="submit">Сохранить преподавателя ✓</button>${button('close-modal', 'Отмена')}</div></form>`);
  }
  function teacherPicker(cohort) {
    const selected = cohort?.teacherIds || [];
    const teachers = db.teachers.filter(t => t.centerId === session.centerId);
    const count = teachers.filter(t => selected.includes(t.id)).length;
    return `<details class="teacher-picker full" data-teacher-picker>
      <summary>Преподаватели потока <span data-teacher-count>${count ? 'Выбрано: ' + count : 'Выбрать'}</span></summary>
      <div class="teacher-options" role="group" aria-label="Преподаватели центра">
        ${teachers.map(t => `<label><input type="checkbox" name="teacher_ids" value="${t.id}" ${selected.includes(t.id) ? 'checked' : ''}><span><strong>${escape(t.name)}</strong><small>${escape((t.subjects || []).join(', '))} · ${t.experience} лет стажа</small></span></label>`).join('')}
      </div>
    </details>`;
  }
  function cohortForm(courseId, cohortId) {
    requireRole('center');
    if (!db.teachers.some(t => t.centerId === session.centerId)) { navigate('/dashboard/center/teachers'); toast('Сначала добавьте преподавателя.'); return; }
    const item = courseId ? course(courseId) : null;
    if (item && item.centerId !== session.centerId) throw new Error('Этот курс принадлежит другому центру.');
    const c = item?.cohorts.find(c => c.id === Number(cohortId));
    const newCourse = !item;
    openModal(`<span class="eyebrow">КАБИНЕТ ЦЕНТРА</span><h2 id="modal-title">${newCourse ? 'Новый курс и первый поток' : c ? 'Редактирование потока' : 'Новый поток'}</h2><p>${newCourse ? 'Программа будет отправлена на модерацию.' : escape(item.title)}</p><form id="cohort-form" data-course="${item?.id || ''}" data-id="${c?.id || ''}"><div class="form-grid">${newCourse ? '<label class="full">Название курса<input name="title" required maxlength="200" placeholder="Например, Подготовка к основному тесту"></label><label class="full">Описание<textarea name="description" required maxlength="3000"></textarea></label><label class="full">Программа · каждый пункт с новой строки<textarea name="program" required maxlength="3000"></textarea></label><label class="full">Направление<select name="subject">' + optionList(db.categories).replace('<option value="">Все</option>', '') + '</select></label>' : ''}<label>Название потока<input name="name" required maxlength="100" value="${escape(c?.name || '')}" placeholder="Вечерняя группа"></label>${teacherPicker(c)}<label>Язык<select name="language">${optionList(['Русский', 'Кыргызский'], c?.language || 'Русский').replace('<option value="">Все</option>', '')}</select></label><label>Дата начала<input name="start" type="date" required value="${escape(c?.start || '')}"></label><label>Дата окончания<input name="end" type="date" required value="${escape(c?.end || '')}"></label><label class="full">Расписание<input name="schedule" required maxlength="150" value="${escape(c?.schedule || '')}" placeholder="Пн, Ср, Пт · 15:00–16:30"></label><label>Цена за весь курс, сом<input name="price" type="number" required min="0" max="1000000" step="1" value="${c?.price ?? ''}"></label><label>Бронь<select name="booking_fee_mode"><option value="fixed" ${c?.bookingFeeMode !== 'percent' ? 'selected' : ''}>Фиксированная сумма, сом</option><option value="percent" ${c?.bookingFeeMode === 'percent' ? 'selected' : ''}>Процент от цены</option></select></label><label>Размер брони<input name="booking_fee" type="number" required min="0" max="${c?.bookingFeeMode === 'percent' ? 100 : 1000000}" step="0.01" value="${c?.fee ?? 0}"><small class="muted">${c?.bookingFeeMode === 'percent' ? 'Процент от цены курса после скидки' : 'Сумма, которую ученик вносит после принятия заявки'}</small></label><label>Количество мест<input name="capacity" type="number" required min="${Math.max(1, c?.enrolled || 0)}" max="500" value="${c?.capacity || 15}"></label><label>Формат<select name="format">${optionList(Object.entries(ORT.formats), c?.format || 'offline').replace('<option value="">Все</option>', '')}</select></label><label>Скидка, %<input name="discount" type="number" min="0" max="100" required value="${c?.discount || 0}"></label><label>Скидка действует до<input name="discountUntil" type="date" value="${escape(c?.discountUntil || '')}"></label></div><div class="form-error" role="alert"></div><div class="form-actions"><button class="btn btn-green" type="submit">${newCourse ? 'Отправить на модерацию' : 'Сохранить поток'} ✓</button>${button('close-modal', 'Отмена')}</div></form>`, true);
    const form = $('#cohort-form'), mode = form.elements.booking_fee_mode;
    mode.addEventListener('change', () => {
      const percent = mode.value === 'percent';
      const amount = form.elements.booking_fee, hint = amount.parentElement.querySelector('small');
      amount.max = percent ? '100' : '1000000';
      amount.step = percent ? '0.01' : '1';
      hint.textContent = percent ? 'Процент от цены курса после скидки' : 'Сумма, которую ученик вносит после принятия заявки';
    });
  }
  function courseEditModal(id) {
    requireRole('center'); const item = course(id);
    if (!item || item.centerId !== session.centerId) throw new Error('Курс недоступен.');
    openModal(`<span class="eyebrow">ПРОГРАММА ОБУЧЕНИЯ</span><h2 id="modal-title">Редактировать курс</h2><form id="course-edit-form" data-id="${item.id}"><label>Название<input name="title" required maxlength="200" value="${escape(item.title)}"></label><label>Описание<textarea name="description" required maxlength="3000">${escape(item.description)}</textarea></label><label>Программа · каждый пункт с новой строки<textarea name="program" required maxlength="3000">${escape(item.program.join('\n'))}</textarea></label><label>Направление<select name="subject">${optionList(db.categories, item.subject).replace('<option value="">Все</option>', '')}</select></label><p class="notice">После изменения программа пройдёт повторную модерацию.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Сохранить и отправить на проверку ↗</button></form>`);
  }
  function trialForm() {
    requireRole('center');
    openModal(`<span class="eyebrow">ПРОБНЫЙ ОРТ</span><h2 id="modal-title">Новое мероприятие</h2><form id="trial-form"><label>Название<input name="title" required maxlength="150"></label>${trialFormatFields()}<datalist id="trial-subjects">${db.categories.map(name => `<option value="${escape(name)}"></option>`).join('')}</datalist><label>Описание<textarea name="description" required maxlength="2000"></textarea></label><div class="form-grid"><label>Дата<input name="day" type="date" required></label><label>Время (Бишкек)<input name="time" type="time" required value="10:00"></label><label>Продолжительность, минут<input name="duration" type="number" min="30" max="480" required value="210"></label><label>Количество мест<input name="capacity" type="number" min="1" max="500" required value="30"></label><label>Цена участия, сом<input name="price" type="number" min="0" max="1000000" step="0.01" required value="" placeholder="Например, 500"></label></div><label>Адрес или ссылка на онлайн-встречу<input name="address" required maxlength="250" value="${escape(center(session.centerId).city + ', ' + center(session.centerId).address)}"></label><p class="notice">Укажите стоимость участия. Введите 0, если тест бесплатный. Платный тест оплачивается онлайн при записи.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Опубликовать тест ↗</button></form>`);
  }
  function trialBookingModal(id) {
    const t = db.trials.find(t => t.id === Number(id));
    if (!t || center(t.centerId)?.status !== 'approved' || t.enrolled >= t.capacity || new Date(t.date) < new Date()) throw new Error('Запись на этот тест уже закрыта.');
    openModal(`<span class="eyebrow">ПОПРОБУЙ СВОИ СИЛЫ</span><h2 id="modal-title">${escape(t.title)}</h2><p>${date(t.date, { hour: '2-digit', minute: '2-digit' })}<br>${escape(t.address)}</p><p class="notice">${t.price ? `Стоимость участия: ${money(t.price)}. Оплата онлайн обязательна для подтверждения места.` : 'Участие бесплатное. Запись сохранится в вашем кабинете.'}</p><form id="trial-booking-form" data-id="${t.id}"><label>Имя и фамилия<input name="name" required maxlength="150" value="${escape(user()?.name)}"></label><label>Телефон<input type="tel" name="phone" required pattern="[+0-9 ()-]{9,20}" value="${escape(user()?.phone)}"></label><label class="card-compare"><input type="checkbox" required> Согласен передать контактные данные организатору теста</label><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">${t.price ? 'Перейти к оплате и записаться ↗' : 'Подтвердить запись ✓'}</button></form>`);
  }
  function compareModal() {
    const items = compare.map(course).filter(Boolean);
    if (!items.length) return;
    const values = [
      ['Учебный центр', i => escape(center(i.centerId).name)], ['Город', i => escape(center(i.centerId).city)],
      ['Выбранный поток', i => escape(displayCohort(i).name)], ['Стоимость за курс', i => '<strong>' + money(ORT.price(displayCohort(i))) + '</strong>'],
      ['Старт', i => date(displayCohort(i).start)],
      ['Расписание', i => escape(displayCohort(i).schedule)], ['Формат', i => ORT.formats[displayCohort(i).format]],
      ['Язык', i => escape(displayCohort(i).language)], ['Свободные места', i => ORT.available(displayCohort(i))],
      ['Преподаватели', i => escape((displayCohort(i).teachers || []).map(t => t.name).join(', ') || displayCohort(i).teacher)]
    ];
    openModal(`<span class="eyebrow">ВЫБИРАЙ ОСОЗНАННО</span><h2 id="modal-title">Сравним твои варианты</h2><p>Показан один подходящий поток каждого курса. Все потоки доступны на странице программы.</p><div class="data-table-wrap"><table class="data-table compare-table"><thead><tr><th scope="col">Условия</th>${items.map(i => `<th scope="col">${escape(i.title)}</th>`).join('')}</tr></thead><tbody>${values.map(([label, get]) => `<tr><th scope="row">${label}</th>${items.map(i => `<td>${get(i)}</td>`).join('')}</tr>`).join('')}<tr><th scope="row">Подробнее</th>${items.map(i => `<td><a class="btn btn-green btn-small" data-close-modal href="#/course/${i.id}?cohort=${displayCohort(i).id}">Открыть курс ↗</a></td>`).join('')}</tr></tbody></table></div>`, true);
  }
  function confirmAction(title, description, action, id, extra = '') {
    openModal(`<span class="eyebrow">ПОДТВЕРЖДЕНИЕ ДЕЙСТВИЯ</span><h2 id="modal-title">${title}</h2><p>${description}</p><div class="form-actions">${button(action, 'Подтвердить', `data-id="${escape(id)}" ${extra}`, 'btn-green')}${button('close-modal', 'Оставить как есть')}</div>`);
  }
  async function mutate(route, method = 'POST', values = {}) {
    const result = await api(route, method, values);
    await refresh();
    return result;
  }
  function reasonModal(title, action, id, extra = '') {
    openModal(`<span class="eyebrow">РЕШЕНИЕ</span><h2 id="modal-title">${title}</h2><form id="reason-form" data-operation="${action}" data-id="${id}" ${extra}><label>Причина<textarea name="reason" required maxlength="1000" placeholder="Объясните решение пользователю"></textarea></label><div class="form-error" role="alert"></div><button type="submit" class="btn btn-green btn-wide">Сохранить решение</button></form>`);
  }
  document.addEventListener('click', async event => {
    const link = event.target.closest('a');
    if (link?.classList.contains('skip-link')) { event.preventDefault(); $('#main').focus(); return; }
    if (link?.hasAttribute('data-close-modal')) closeModal();
    if (link?.closest('#navigation')) closeNavigation();
    const element = event.target.closest('[data-action]');
    if (!element || element.disabled) return;
    const {action,id,role} = element.dataset;
    element.disabled = true;
    try {
      if (action === 'menu') {
        if ($('#navigation').classList.contains('open')) closeNavigation();
        else {
          $('#navigation').classList.add('open');
          element.setAttribute('aria-expanded', 'true');
          element.setAttribute('aria-label', 'Закрыть меню');
        }
      }
      else if (action === 'retry') await refresh();
      else if (action === 'close-modal') closeModal();
      else if (action === 'account') session ? navigate(dashboardHome(session.role)) : authModal();
      else if (action === 'edit-center-profile') editCenterProfile();
      else if (action === 'edit-center-avatar') editCenterAvatar(center(session.centerId));
      else if (action === 'edit-student-profile') openStudentProfileEditor();
      else if (action === 'remove-avatar') { await mutate('me/avatar/', 'DELETE'); openStudentProfileEditor(); }
      else if (action === 'remove-center-photo') confirmAction('Удалить фотографию?', 'Она исчезнет со страницы центра.', 'confirm-remove-center-photo', id);
      else if (action === 'confirm-remove-center-photo') { await mutate(`center/photos/${Number(id)}/`, 'DELETE'); closeModal(); }
      else if (action === 'workspace') {
        if(session?.role === role) navigate('/dashboard/'+role+'/overview');
        else { afterLogin=null; authModal(role); }
      }
      else if (action === 'auth-mode') authModal(role,element.dataset.register === 'true');
      else if (action === 'google-auth') await startGoogleAuth(element);
      else if (action === 'forgot-password') {
        const email=element.dataset.email || $('#auth-form [name="email"]')?.value.trim();
        if(!email){const box=$('#auth-form .form-error');if(box)box.textContent='Сначала укажите электронную почту.';else toast('Сначала укажите электронную почту.');}
        else{await api('auth/password-reset/request/','POST',{email});emailCodeModal(email,'reset','Если для этой почты есть активный аккаунт, мы отправили код на адрес');}
      }
      else if (action === 'resend-verification') { closeModal();authModal(authRole,true);$('#auth-form [name="email"]').value=element.dataset.email || '';toast('Повторите регистрацию с теми же данными, чтобы получить новый код.'); }
      else if (action === 'logout') { await api('auth/logout/','POST',{}); await refresh(); navigate('/'); toast('Вы вышли из аккаунта.'); }
      else if (action === 'favorites') navigate('/favorites');
      else if (action === 'favorite') {
        if (!session || session.role !== 'student') { authModal('student'); return; }
        const n=Number(id), saved=!db.favorites.includes(n);
        await mutate('favorites/','POST',{kind:'course',id:n,saved});
        const scroll=scrollY; render(); scrollTo(0,scroll); toast(saved?'Курс сохранён.':'Курс удалён из избранного.');
      }
      else if (action === 'favorite-center') {
        if (!session || session.role !== 'student') { authModal('student'); return; }
        const n=Number(id), saved=!(db.favoriteCenters||[]).includes(n);
        await mutate('favorites/','POST',{kind:'center',id:n,saved});
        const scroll=scrollY; render(); scrollTo(0,scroll); toast(saved?'Центр добавлен в избранное.':'Центр удалён из избранного.');
      }
      else if (action === 'notifications') session ? navigate('/dashboard/'+session.role+'/notifications') : authModal();
      else if (action === 'notification-read') await mutate(`notifications/${id}/read/`);
      else if (action === 'notifications-read-all') {const result=await mutate('notifications/read-all/');toast(`Отмечено прочитанными: ${result.count}.`);}
      else if (action === 'subject') location.hash=queryURL({subject:element.dataset.subject});
      else if (action === 'remove-filter') {
        const key = element.dataset.key, form = $('#filters-form');
        if (key === 'query') { const search = $('#catalog-search input'); if (search) search.value = ''; }
        const field = form?.elements[key]; if (field) { if (field.type === 'checkbox') field.checked = false; else field.value = ''; }
        liveFilter(); $('#catalog-search input')?.focus({ preventScroll: true });
      }
      else if (action === 'reset-filters') navigate('/catalog'+(current.params.has('favorites')?'?favorites=1':''));
      else if (action === 'filters') { const open=$('#filters-panel').classList.toggle('open'); element.setAttribute('aria-expanded',String(open)); }
      else if (action === 'compare') compareModal();
      else if (action === 'clear-compare') {compare=[];updateHeader();document.querySelectorAll('[data-compare]').forEach(c=>c.checked=false);}
      else if (action === 'select-cohort') {const found=ORT.findCohort(db,id);navigate(`/course/${found.course.id}?cohort=${id}`);}
      else if (action === 'book') requireStudent(()=>bookingModal(Number(id)));
      else if (action === 'my-applications') {closeModal();navigate('/dashboard/student/applications');}
      else if (action === 'trial-book') requireStudent(()=>{
        const pending = db.trialRegistrations.find(r => r.testId === Number(id) && r.userId === user()?.id && r.status === 'pending_payment');
        if (pending) payForTrial(pending.id).catch(error => toast(error.message));
        else trialBookingModal(Number(id));
      });
      else if (action === 'trial-pay') {
        await payForTrial(id);
      }
      else if (action === 'review') reviewModal(Number(id));
      else if (action === 'review-course') requireStudent(()=>{const a=db.applications.find(a=>a.courseId===Number(id)&&a.userId===user().id&&a.status==='accepted'&&!db.reviews.some(r=>r.applicationId===a.id));if(!a)throw new Error('Отзыв доступен после принятия заявки, один раз для каждой заявки.');reviewModal(a.id);});
      else if (action === 'cancel-application') confirmAction('Отменить заявку?','Учебный центр увидит отмену. Если заявка была принята, место освободится.','confirm-cancel',id);
      else if (action === 'confirm-cancel') {await mutate(`applications/${id}/cancel/`);closeModal();toast('Заявка отменена.');}
      else if (action === 'center-trial-result') centerTrialResultModal(id);
      else if (action === 'center-trial-attended' || action === 'center-trial-missed') {
        const outcome = action === 'center-trial-attended' ? 'attended' : 'missed';
        await saveCenterTrialOutcome(id, {outcome});
        toast('Посещаемость сохранена.');
      }
      else if (action === 'cancel-trial') confirmAction('Отменить запись на тест?','Место станет доступно другим участникам.','confirm-cancel-trial',id);
      else if (action === 'add-card' || action === 'pay-application') {
        requireRole('student'); element.disabled = true;
        try {
          const isCourse = action === 'pay-application';
          const route = isCourse ? `applications/${Number(id)}/payments/` : 'billing/cards/setup/';
          const result = await api(route, 'POST', isCourse ? {purpose: element.dataset.purpose} : {});
          if (!/^https:\/\/checkout\.stripe\.com\//.test(result.url || '')) throw new Error('Не удалось открыть страницу оплаты Stripe.');
          toast('Переходим на защищённую страницу Stripe…');
          location.assign(result.url);
        }
        catch (error) {
          if (action === 'pay-application') await refresh().catch(() => {});
          throw error;
        }
        finally { element.disabled = false; }
      }
      else if (action === 'cash-payment') confirmAction('Подтвердить наличную оплату?', `Отметить ${element.dataset.purpose === 'booking' ? 'бронь' : 'остаток курса'} оплаченной наличными? Используйте это действие после получения денег центром.`, 'confirm-cash-payment', id, `data-purpose="${escape(element.dataset.purpose)}"`);
      else if (action === 'confirm-cash-payment') {await mutate(`center/applications/${id}/cash-payment/`, 'POST', {purpose: element.dataset.purpose});closeModal();toast('Наличная оплата записана.');}
      else if (action === 'refresh-cards') loadCards();
      else if (action === 'delete-card') confirmAction('Удалить карту?', 'Карта будет отвязана от вашего аккаунта в Stripe.', 'confirm-delete-card', id);
      else if (action === 'confirm-delete-card') { await api(`billing/cards/${Number(id)}/`, 'DELETE'); closeModal(); toast('Карта удалена.'); loadCards(); }
      else if (action === 'confirm-cancel-trial') {await mutate(`trial-registrations/${id}/cancel/`);closeModal();toast('Запись отменена.');}
      else if (action === 'confirmation') {
        requireRole('student');const a=db.applications.find(a=>a.id===Number(id)&&a.userId===user().id&&a.status==='accepted');
        if(!a)throw new Error('Подтверждение недоступно.');const found=ORT.findCohort(db,a.cohortId);
        openModal(`<div class="success-icon">✓</div><h2 id="modal-title">Вы записаны!</h2><p>${escape(a.name)}, центр «${escape(center(a.centerId).name)}» принял вашу заявку.</p><div class="notice"><b>${escape(found.course.title)}</b><br>${escape(found.cohort.name)}<br>Старт ${date(found.cohort.start)}<br>${escape(found.cohort.schedule)}<br>${escape(center(a.centerId).address)}</div>${button('close-modal','До встречи на занятиях','','btn-green')}`);
      }
      else if(action==='teacher-form')teacherForm(Number(id)||null);
      else if(action==='course-form')cohortForm();
      else if(action==='cohort-form')cohortForm(Number(element.dataset.course),Number(id)||null);
      else if(action==='course-edit')courseEditModal(Number(id));
      else if(action==='toggle-cohort') {const found=ORT.findCohort(db,id);await mutate(`center/cohorts/${id}/${found.cohort.status==='open'?'close':'open'}/`);toast('Статус набора обновлён.');}
      else if(action==='trial-form')trialForm();
      else if(action==='decide') {await mutate(`center/applications/${id}/accept/`);toast('Заявка принята. Абитуриент получит уведомление.');}
      else if(action==='reject-application') reasonModal('Отклонить заявку','application',id);
      else if(action==='moderate') {
        const kind=element.dataset.kind;
        if(element.dataset.status==='rejected')reasonModal('Причина отклонения','moderate',id,`data-kind="${escape(kind)}"`);
        else {await mutate(`admin/${kind}/${id}/approve/`);toast('Одобрено. Пользователь получит уведомление.');}
      }
      else if (action === 'block-user') {
        const panel = element.closest('#admin-users-list');
        element.disabled = true;
        try {
          await api(`users/${Number(id)}/${element.dataset.access}/`, 'POST', {});
          if (panel.isConnected) await loadAdminUsers(panel);
          toast('Доступ пользователя изменён.');
        } finally { element.disabled = false; }
      }
      else if(action==='remove-category') {const name=db.categories[Number(element.dataset.index)];const d=await api('dictionary/');const c=d.categories.find(c=>c.name===name);if(!c)throw new Error('Категория не найдена.');await mutate(`admin/categories/${c.id}/`,'DELETE');toast('Категория удалена.');}
      else if(action==='demo')openModal(`<span class="eyebrow">О ПЛАТФОРМЕ</span><h2 id="modal-title">Багыт — твой путь к ОРТ</h2><p>Найди программу, сравни потоки, подай заявку и следи за решением центра. Данные аккаунта, заявки и отзывы сохраняются на платформе.</p><p class="notice">После принятия заявки бронь можно внести онлайн через Stripe или наличными в центре. Остаток курса оплачивается после начала занятий. Онлайн-оплата доступна после настройки Stripe.</p><p>Начальные центры и программы добавлены как примеры для знакомства с платформой. Новые программы и отзывы проходят модерацию.</p><div class="form-actions">${button('close-modal','Понятно','','btn-green')}</div>`);
    }catch(error){toast(error.message||'Не удалось выполнить действие.');}
    finally{if(element.isConnected)element.disabled=false;}
  });
  document.addEventListener('input', event => {
    const form = event.target.form;
    if (form?.id === 'center-trial-outcome-form' && form.dataset.format === 'general'
        && event.target.type === 'number') updateTrialScorePreview(form);
    if (event.target.form?.id === 'favorite-search') { updateFavoriteSearch(event.target.form); return; }
    if (!event.target.closest('#filters-form, #catalog-search')) return;
    clearTimeout(liveTimer); liveTimer = setTimeout(liveFilter, event.target.name === 'query' || event.target.type === 'number' ? 250 : 0);
  });
  document.addEventListener('change',event=>{
    const target=event.target;
    if (target.name === 'result_format') {
      const subject = target.form?.querySelector('[name="subject"]');
      if (subject) {
        subject.closest('label').hidden = target.value === 'general';
        subject.disabled = target.value === 'general';
        subject.required = !subject.disabled;
      }
    }
    if (target.matches('[name="teacher_ids"]')) {
      const picker = target.closest('[data-teacher-picker]');
      const count = picker.querySelectorAll('input:checked').length;
      picker.querySelector('[data-teacher-count]').textContent = count ? 'Выбрано: ' + count : 'Выбрать';
    }
    if(target.matches('[data-compare]')){const id=Number(target.dataset.compare);if(target.checked&&!compare.includes(id)){if(compare.length===3){target.checked=false;return toast('Можно сравнить до трёх курсов.');}compare.push(id);}else compare=compare.filter(n=>n!==id);updateHeader();}
    if(target.id==='sort')location.hash=queryURL({...Object.fromEntries(current.params),sort:target.value});
    if(target.id==='cohort-select')navigate(`/course/${target.dataset.course}?cohort=${target.value}`);
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!(form instanceof HTMLFormElement))return;
    event.preventDefault();if(form.dataset.busy||!form.reportValidity())return;
    if (form.id === 'favorite-search') { updateFavoriteSearch(form); return; }
    form.dataset.busy='1';const submit=form.querySelector('[type="submit"]');if(submit)submit.disabled=true;
    const values=Object.fromEntries(new FormData(form)),id=form.dataset.id,errorBox=form.querySelector('.form-error');if(errorBox)errorBox.textContent='';
    try{
      if(form.id==='hero-search'){location.hash=queryURL(values);return;}
      if (form.id === 'payment-ledger-filter') { navigate(paymentLedgerPath(values)); return; }
      if (form.id === 'admin-users-filter') { navigate('/dashboard/admin/users' + adminUsersQuery(values.q)); return; }
      if(form.id==='filters-form'||form.id==='catalog-search'){clearTimeout(liveTimer);liveFilter();const panel=$('#filters-panel');if(panel?.classList.contains('open')){panel.classList.remove('open');$('.mobile-filters')?.setAttribute('aria-expanded','false');}if(form.id==='filters-form')$('.results-top')?.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'start'});return;}
      if(form.id==='auth-form'){
        const callback=afterLogin;afterLogin=null;
        const result=await api(form.dataset.register==='true'?'auth/register/':'auth/login/','POST',values);
        if(result.verification_required){emailCodeModal(result.email,'verify','Мы отправили шестизначный код подтверждения на адрес');return;}
        closeModal();await refresh();
        if(callback&&session.role==='student')callback();else navigate(form.dataset.register === 'true' && session.role === 'center' ? '/dashboard/center/profile' : dashboardHome(session.role));
      }
      else if(form.id==='email-code-form'){
        const purpose=form.dataset.purpose;
        if(purpose==='verify'){await api('auth/verify-email/','POST',values);closeModal();await refresh();navigate(session.role === 'center' ? '/dashboard/center/profile' : dashboardHome(session.role));toast('Почта подтверждена. Добро пожаловать в Багыт!');}
        else{await api('auth/password-reset/verify-code/','POST',{email:values.email,code:values.code});resetPasswordModal(values.email,values.code);}
      }
      else if(form.id==='reset-password-form'){
        if(values.password!==values.password2)throw new Error('Пароли не совпадают. Проверьте повторный ввод.');
        await api('auth/password-reset/','POST',values);authModal(authRole,false);toast('Пароль изменён. Теперь войдите с новым паролем.');
      }
      else if(form.id==='booking-form'){
        const result=await mutate('applications/','POST',{...values,cohort_id:Number(id)});const a=db.applications.find(a=>a.id===result.id);successModal(a);
      }
      else if (form.id === 'center-photo-form') await uploadCenterPhotos(form, values);
      else if (form.id === 'avatar-form' || form.id === 'center-avatar-form') {
        const student = form.id === 'avatar-form';
        const image = await photoToJpeg(form.elements.photo.files[0], 512);
        await mutate(student ? 'me/avatar/' : 'center/photos/', 'POST', {image, kind: 'profile'});
        if (student) openStudentProfileEditor();
        else closeModal();
        toast('Фотография сохранена.');
      }
      else if(form.id==='profile-form'||form.id==='center-profile-form'){
        await mutate('me/','PATCH',values);
        if (form.id === 'center-profile-form') closeModal();
        toast('Профиль сохранён.');
      }
      else if(form.id==='password-form'){await api('auth/password/','POST',values);form.reset();toast('Пароль изменён.');}
      else if (form.id === 'attendance-cohort') {
        navigate(attendancePath(values.cohort));
      } else if (form.id === 'attendance-date') {
        navigate(attendancePath(form.dataset.cohort, values.date, values.start_time));
      } else if (form.id === 'attendance-marks') {
        const panel = form.closest('#course-attendance');
        const marks = [...form.querySelectorAll('[data-application]')]
          .filter(select => select.value !== select.dataset.original)
          .map(select => ({application_id: Number(select.dataset.application), status: select.value}));
        const payload = {date: form.dataset.date, start_time: form.dataset.start, marks};
        if (values.duration_minutes !== form.elements.duration_minutes.dataset.original) {
          payload.duration_minutes = Number(values.duration_minutes);
        }
        const data = await api(`center/cohorts/${Number(panel.dataset.cohort)}/attendance/`, 'POST', payload);
        if (panel.isConnected) {
          renderAttendance(panel, data);
          toast('Посещаемость сохранена.');
        }
      }
      else if (form.id === 'center-trial-format-form') {
        await mutate(`center/trial-tests/${Number(id)}/result-format/`, 'PATCH', values);
        toast('Формат теста сохранён.');
      }
      else if (form.id === 'center-trial-upload-form') {
        const file = form.elements.file.files[0];
        if (!file || !file.name.toLowerCase().endsWith('.xlsx') || file.size > 900000) {
          throw new Error('Загрузите файл Excel (.xlsx) размером до 900 КБ.');
        }
        const result = await mutate(`center/trial-tests/${Number(id)}/results-file/`, 'POST', new FormData(form));
        toast(`Опубликовано: ${result.published}. Не пришли: ${result.missed}. Без изменений: ${result.unchanged}.`);
      }
      else if (form.id === 'center-trial-outcome-form') {
        const payload = {outcome: 'publish', feedback: values.feedback};
        if (form.dataset.format === 'general') {
          payload.section_scores = Object.fromEntries(generalTrialSections.map(([key]) => [key, Number(values[key])]));
        } else payload.score = Number(values.score);
        await saveCenterTrialOutcome(id, payload);
        closeModal(); toast('Результат опубликован.');
      }
      else if(form.id==='trial-booking-form'){
        const result=await mutate(`trial-tests/${id}/registrations/`,'POST',values);
        if(result.checkout_url){if(!/^https:\/\/checkout\.stripe\.com\//.test(result.checkout_url))throw new Error('Не удалось открыть оплату Stripe.');location.assign(result.checkout_url);return;}
        closeModal();navigate('/dashboard/student/tests');toast('Вы записаны на тест.');
      }
      else if(form.id==='review-form'){await mutate(`applications/${id}/review/`,'POST',values);closeModal();toast('Спасибо! Отзыв отправлен на модерацию.');}
      else if(form.id==='cohort-form'){
        const courseId=Number(form.dataset.course);let route,method='POST';
        if(id){route=`center/cohorts/${id}/`;method='PATCH';}else if(courseId)route=`center/courses/${courseId}/cohorts/`;else route='center/courses/';
        values.teacher_ids=new FormData(form).getAll('teacher_ids').map(Number);
        if(!values.teacher_ids.length)throw new Error('Выберите преподавателя.');
        await mutate(route,method,values);closeModal();navigate('/dashboard/center/courses');toast(courseId?'Поток сохранён.':'Курс отправлен на модерацию.');
      }
      else if(form.id==='teacher-form'){
        values.subjects=values.subjects.split(/[\n,]+/).map(subject=>subject.trim()).filter(Boolean);
        await mutate(id?`center/teachers/${id}/`:'center/teachers/',id?'PATCH':'POST',values);
        closeModal();navigate('/dashboard/center/teachers');toast('Преподаватель сохранён.');
      }
      else if(form.id==='course-edit-form'){await mutate(`center/courses/${id}/`,'PATCH',values);closeModal();toast('Программа отправлена на повторную проверку.');}
      else if(form.id==='trial-form'){await mutate('center/trial-tests/','POST',{...values,price:Number(values.price),starts_at:values.day+'T'+values.time+':00+06:00'});closeModal();navigate('/dashboard/center/tests');toast('Пробный тест опубликован.');}
      else if(form.id==='category-form'){await mutate('admin/categories/','POST',values);toast('Категория добавлена.');}
      else if(form.id==='reason-form'){
        const route=form.dataset.operation==='application'?`center/applications/${id}/reject/`:`admin/${form.dataset.kind}/${id}/reject/`;
        await mutate(route,'POST',values);closeModal();toast('Решение сохранено.');
      }
    }catch(error){if(errorBox?.isConnected)errorBox.textContent=error.message;else toast(error.message);}
    finally{if(form.isConnected){delete form.dataset.busy;if(submit)submit.disabled=false;}}
  });
  function registrationIsOpen() {
    return $('#modal').open && Boolean($('#auth-form[data-register="true"]'));
  }
  let modalPointerStartedInside = false;
  $('#modal').addEventListener('pointerdown', event => {
    modalPointerStartedInside = event.target !== $('#modal');
  });
  $('#modal').addEventListener('click', event => {
    const startedInside = modalPointerStartedInside;
    modalPointerStartedInside = false;
    if (event.target !== $('#modal') || startedInside || registrationIsOpen() || event.detail === 0) return;
    const rect = $('#modal').getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeModal();
  });
  $('#modal').addEventListener('cancel', event => {
    if (registrationIsOpen()) event.preventDefault();
  });
  window.addEventListener('pageshow', event => {
    if (!event.persisted) return;
    document.querySelectorAll('[data-action="google-auth"]').forEach(button => { delete button.dataset.redirecting; button.removeAttribute('aria-busy'); button.disabled = false; const label = button.querySelector('span'); if (label) label.textContent = GOOGLE_LABEL; });
    if (current.path === '/dashboard/student/tests') refresh().catch(error => toast(error.message));
  });
  $('#modal').addEventListener('close',()=>{clearEmailCodeTimer();afterLogin=null;});
  window.addEventListener('hashchange', async () => {
    if (!registrationIsOpen()) closeModal();
    const page = location.hash.split('?')[0];
    const formPage = ['#/dashboard/center/students', '#/dashboard/admin/payments', '#/dashboard/admin/users'].includes(page);
    const cached = !$('#modal').open && db.courses.length && !formPage;
    if (cached) { render(); scrollTo(0, 0); $('#main').focus({preventScroll:true}); }
    document.documentElement.classList.add('is-loading');
    try {
      await refresh();
      if (!cached && !$('#modal').open) {
        scrollTo(0, 0);
        $('#main').focus({preventScroll:true});
      }
    } catch (error) { toast(error.message); }
    finally { document.documentElement.classList.remove('is-loading'); }
  });
  // Stripe Checkout returns to the same SPA document with a query string. Hash
  // navigation alone does not reload it, so handle the payment result explicitly.
  const paymentReturn = new URLSearchParams(location.search).get('payment');
  if (paymentReturn === 'done' || paymentReturn === 'cancelled') {
    const cleanUrl = location.pathname + location.hash;
    history.replaceState(null, '', cleanUrl);
    api('auth/csrf/').then(refresh).then(() => {
      toast(paymentReturn === 'done'
        ? 'Платёж принят Stripe. Проверяем обновлённый статус записи.'
        : 'Оплата отменена. Вы можете попробовать снова.');
    }).catch(error => toast(error.message));
  }
  $('#main').innerHTML='<div class="container section skeleton-page" role="status" aria-label="Загружаем курсы"><div class="skeleton skeleton-line"></div><div class="skeleton skeleton-title"></div><div class="course-grid">'+'<div class="skeleton skeleton-card"></div>'.repeat(3)+'</div></div>';
  api('auth/csrf/').then(refresh).then(googleAuthNotice).catch(error=>{$('#main').innerHTML=`<div class="container section"><div class="empty-state"><h1>Нет связи с сервером</h1><p>${escape(error.message)}</p><button class="btn btn-green" data-action="retry">Повторить</button></div></div>`;});
})();
