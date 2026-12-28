// 输入为本机文档列表、当前问题和 R02 的事件流。
// 输出为本标签页中的独立会话和逐轮引用。
// 位置为浏览器端交互入口，不依赖第三方脚本。
'use strict';
const $ = id => document.getElementById(id);
const mobile = matchMedia('(max-width:740px)');
const storeKey = 'forge:r02:bailian:threads';
let catalog = null, disconnected = false, active, timer, service = null;
let threads = [];
const fresh = () => ({id: crypto.randomUUID(), turns: [], draft: ''});
const action = (url, data, options = {}) => fetch(url, {
  method: 'POST', headers: {'Content-Type': 'application/json'},
  body: JSON.stringify(data), ...options
});
const element = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
};
function icon(symbol) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  use.setAttribute('href', '#' + symbol);
  svg.append(use);
  svg.setAttribute('aria-hidden', 'true');
  return svg;
}
function control(symbol, title, fn, cls = '', compact = false) {
  const button = element('button', cls);
  button.ariaLabel = title;
  button.title = title;
  button.append(icon(symbol));
  if (!compact) button.append(element('span', '', title));
  button.onclick = fn;
  return button;
}
function toast(text) {
  clearTimeout(timer);
  $('toast').textContent = text;
  $('toast').hidden = false;
  timer = setTimeout(() => { $('toast').hidden = true; }, 2900);
}
function save() {
  try { sessionStorage.setItem(storeKey, JSON.stringify({id: active.id, threads})); }
  catch { toast('标签页存储已满，新的记录仅在本次浏览中保留。'); }
}
function restore() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(storeKey));
    if (Array.isArray(saved?.threads) && saved.threads.length) {
      threads = saved.threads;
      for (const thread of threads) for (const turn of thread.turns) {
        if (turn.pending) Object.assign(turn, {pending: false, error: '上次回答已中断，请重试。'});
      }
      active = threads.find(t => t.id === saved.id) || threads[0];
    }
  } catch { threads = []; }
  if (!active) threads.push(active = fresh());
}
function drawer(open) {
  document.body.classList.toggle('drawer', open && mobile.matches);
  $('shade').hidden = !(open && mobile.matches);
  document.querySelector('main').inert = !$('shade').hidden;
  if (open && mobile.matches) $('new').focus();
}
$('show').onclick = () => {
  document.body.classList.remove('fold');
  drawer(true);
};
$('hide').onclick = () => {
  if (!mobile.matches) document.body.classList.add('fold');
  drawer(false);
  $('show').focus();
};
$('shade').onclick = () => drawer(false);
mobile.addEventListener('change', () => drawer(false));
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('shade').hidden) drawer(false);
});
function switchTo(next) {
  active = next;
  drawer(false);
  $('question').value = next.draft || '';
  $('messages').replaceChildren(...next.turns.map(render));
  navigation();
  prepare();
  bottom();
  save();
}
$('new').onclick = () => {
  const thread = fresh();
  threads.unshift(thread);
  switchTo(thread);
  if (!mobile.matches) $('question').focus();
};
function remove(thread) {
  if (thread.turns.some(t => t.pending)) return toast('请等回答结束再删除。');
  if (thread.turns.length && !confirm('删除此会话及其中的问答记录？')) return;
  threads.splice(threads.indexOf(thread), 1);
  if (!threads.length) threads.push(fresh());
  if (active === thread) switchTo(threads[0]);
  else { navigation(); save(); }
}
function caption(thread) {
  return thread.turns[0]?.question || '新会话';
}
function navigation() {
  $('name').textContent = active.turns.length ? caption(active) : '掌柜智库 · 商品问答';
  $('welcome').hidden = !!active.turns.length;
  $('threads').replaceChildren(...threads.map(t => {
    const item = element('div', t === active ? 'thread current' : 'thread');
    const button = control('chat', caption(t), () => switchTo(t), 'select');
    if (t === active) button.setAttribute('aria-current', 'true');
    item.append(button, control('close', '删除会话', () => remove(t), 'icon', true));
    return item;
  }));
}
function bottom() { $('scroll').scrollTop = $('scroll').scrollHeight; }
function prepare() {
  const box = $('question');
  box.style.height = 'auto';
  box.style.height = box.scrollHeight + 'px';
  const busy = active.turns.at(-1)?.pending;
  $('send').disabled = !!busy || !box.value.trim() || catalog === null;
  $('send').title = busy ? '正在回答' : '发送问题';
  $('send').setAttribute('aria-label', $('send').title);
}
function availability() {
  const count = catalog?.length;
  const setup = !!service && !service.ready;
  $('reason').textContent = service?.reason || '';
  $('privacy').textContent = setup ? '尚未启用百炼，本机不会发送资料' : '百炼将处理提问与相关资料，可能计费';
  $('state').textContent = disconnected ? '资料库不可用' : count == null ? '连接中' : setup ? '百炼待配置' : '百炼已配置';
  document.querySelector('.status').classList.toggle('ok', count != null && !setup);
  $('amount').textContent = count ?? '–';
  $('greeting').textContent = disconnected ? '暂时无法连接资料库' :
    setup ? '掌柜智库待配置' : count === 0 ? '从第一份商品资料开始' : '想了解哪件商品？';
  $('hint').textContent = disconnected ? '请检查本机服务和数据库，再重新连接。' :
    setup ? service.reason + ' 配置完成后即可导入资料并提问。' :
    count === 0 ? '导入说明文档，提问后即可查看原文出处。' :
    count ? '已收录 ' + count + ' 份资料。输入商品名称和问题，查找相关原文。' : '正在读取本机资料库…';
  $('begin').hidden = !(disconnected || setup || count === 0);
  $('begin').querySelector('span').textContent = disconnected ? '重新连接' : setup ? '查看配置说明' : '导入资料';
  $('begin').querySelector('svg').toggleAttribute('hidden', disconnected || setup);
  $('question').placeholder = setup ? '请先在服务器配置百炼服务…' : count === 0 ? '可以先写下问题，导入资料后再发送…' : '输入商品名称、型号或问题…';
  prepare();
}
async function checked(response) {
  if (response.ok) return response;
  const message = await response.json().catch(() => null);
  throw new Error(message?.detail || '服务暂时不可用，请稍后重试。');
}
let latest = 0;
async function refresh() {
  const current = ++latest;
  try {
    const [docs, health] = await Promise.all(['/documents','/health'].map(async path =>
      (await checked(await fetch(path, {signal: AbortSignal.timeout(12000)}))).json()));
    if (current !== latest) return;
    catalog = docs;
    service = health;
    disconnected = false;
  } catch {
    if (current !== latest) return;
    catalog = null;
    service = null;
    disconnected = true;
  }
  availability();
  list();
}
function list() {
  $('summary').textContent = disconnected ? '无法读取资料库' : catalog == null ? '正在读取…' : '共 ' + catalog.length + ' 份资料';
  $('files').replaceChildren();
  if (disconnected) {
    $('files').append(control('books', '重新连接', refresh));
  } else if (!catalog?.length) {
    $('files').append(element('p', '', '百炼资料库为空。导入已授权的商品资料后即可提问。'));
  } else for (const doc of catalog) {
    const row = element('div', 'file');
    const label = element('div');
    label.append(element('strong', '', doc.title), element('p', '', doc.product + ' · ' + doc.chunks + ' 个片段'));
    row.append(icon('doc'), label);
    $('files').append(row);
  }
}
function setupNeeded() {
  if (!service || service.ready) return false;
  $('vault').close();
  $('setup').showModal();
  return true;
}
$('dismiss').onclick = () => $('setup').close();
$('refresh').onclick = async () => {
  await refresh();
  if (disconnected || service?.ready) $('setup').close();
  else toast('配置尚未就绪');
};
function openVault(importing) {
  if (importing && setupNeeded()) return;
  $('permit').checked = false;
  $('vaultTitle').textContent = importing ? '导入商品资料' : '商品资料库';
  $('catalog').hidden = importing;
  $('importer').hidden = !importing;
  if (!importing) { list(); refresh(); }
  if (!$('vault').open) $('vault').showModal();
  if (importing) $('product').focus();
}
$('begin').onclick = () => disconnected ? refresh() : openVault(true);
$('library').onclick = $('cancel').onclick = () => openVault(false);
$('exit').onclick = () => $('vault').close();
$('attach').onclick = $('more').onclick = () => openVault(true);
$('file').onchange = () => {
  const file = $('file').files[0];
  if (file) $('title').value = file.name.replace(/\.(md|txt)$/i, '').slice(0, 100);
  $('notice').textContent = '';
};
$('importer').onsubmit = async e => {
  e.preventDefault();
  if ($('submit').disabled) return;
  const file = $('file').files[0];
  $('submit').disabled = true;
  $('submit').textContent = '正在导入…';
  $('notice').textContent = '';
  try {
    if (!file || !/\.(txt|md)$/i.test(file.name) || file.size > 600000) {
      throw new Error('请选择不超过 600 KB 的 TXT 或 Markdown 文件。');
    }
    let content;
    try { content = new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer()); }
    catch { throw new Error('无法读取文件，请确认文件使用 UTF-8 编码。'); }
    if (!content.trim() || [...content].length > 150000) throw new Error('正文不能为空或超过 15 万字。');
    const data = {content, consent: $('permit').checked, brand: $('brand').value.trim(),
      model: $('model').value.trim(), category: $('category').value.trim(), product: $('product').value.trim(), title: $('title').value.trim()};
    const response = await checked(await action('/documents', data, {signal: AbortSignal.timeout(4200000)}));
    const result = await response.json();
    $('importer').reset();
    $('vault').close();
    await refresh();
    toast(result.created ? '导入完成，共 ' + result.chunks + ' 个片段' : '资料已存在，无需重复导入');
    if (!mobile.matches) $('question').focus();
  } catch (err) {
    $('notice').textContent = err.name === 'Error' ? err.message : '未能确认导入结果，请检查连接和资料库。';
    if (!$('vault').open) toast($('notice').textContent);
  } finally {
    $('permit').checked = false;
    $('submit').disabled = false;
    $('submit').textContent = '确认导入';
  }
};
function evidence(result, article) {
  const actions = element('div', 'chips');
  article.append(actions);
  const details = [];
  for (const source of result.contexts) {
    const cited = result.citations.includes(source.chunk_id);
    const item = element('details', cited ? 'cited' : '');
    const label = [source.product, source.title, source.section, '片段 ' + source.position].filter(Boolean).join(' · ');
    item.append(element('summary', '', (cited ? '引用原文 · ' : '检索片段 · ') + label),
      element('p', '', source.content));
    if (cited) actions.append(control('doc', '引用 · ' + source.title, () => {
      item.hidden = false;
      item.open = !item.open;
      if (!item.open) item.hidden = !details.some(d => d !== item && !d.hidden);
      else item.scrollIntoView({block:'nearest'});
    }, 'cite'));
    item.hidden = true;
    article.append(item);
    details.push(item);
  }
  if (details.length) {
    const toggle = control('expand', '查看证据 (' + details.length + ')', () => {
      const expand = toggle.getAttribute('aria-expanded') !== 'true';
      toggle.setAttribute('aria-expanded', String(expand));
      toggle.firstElementChild.nextSibling.textContent = expand ? '收起证据' : '查看证据 (' + details.length + ')';
      for (const d of details) { d.hidden = !expand; d.open = false; }
      if (expand) {
        details[0].open = true;
        details[0].scrollIntoView({block:'nearest'});
      }
    });
    actions.append(toggle);
  }
  actions.append(control('copy', '复制回答', async () => {
    try { await navigator.clipboard.writeText(result.answer); toast('已复制回答'); }
    catch { toast('复制失败，请选择文字手动复制。'); }
  }, '', true));
}
function render(turn) {
  const article = element('article');
  const by = element('div', 'byline');
  const mark = document.createElement('img');
  mark.alt = '';
  mark.src = '/web/mark.svg';
  by.append(mark, '掌柜智库');
  article.append(element('div', 'ask', turn.question), by);
  if (turn.error) {
    article.append(element('p', 'reply failed', turn.error));
    const actions = element('div', 'chips');
    actions.append(control('arrow', '重新编辑', () => {
      if (active.turns.at(-1)?.pending) return;
      $('question').value = turn.question;
      prepare();
      $('question').focus();
    }));
    article.append(actions);
  } else if (turn.pending) {
    article.append(element('p', 'reply waiting', turn.text || '正在请求百炼并检索资料…'));
  } else {
    const result = turn.result;
    by.append(element('span', '', {answer:'百炼回答', clarify:'需要确认', abstain:'依据不足'}[result.status]));
    article.append(element('p', 'reply', result.answer));
    evidence(result, article);
  }
  return article;
}
async function readStream(response, update) {
  const stream = response.body.pipeThrough(new TextDecoderStream());
  let buffer = '';
  for await (const chunk of stream) {
    buffer += chunk;
    let index;
    while ((index = buffer.indexOf('\n\n')) >= 0) {
      const lines = buffer.slice(0,index).split('\n');
      buffer = buffer.slice(index + 2);
      const name = lines[0].slice(7);
      const data = JSON.parse(lines[1].slice(6));
      if (name === 'error') throw new Error(data.detail);
      if (name === 'delta') update(data.text);
      if (name === 'final') return data;
    }
  }
  throw new Error('回答中断，请重试。');
}
async function submit(question) {
  if (!question || active.turns.at(-1)?.pending) return;
  if (disconnected) { await refresh(); if (disconnected) return toast('暂时无法连接资料库。'); }
  if (setupNeeded()) return;
  if (!catalog?.length) { openVault(true); return; }
  if (!confirm('本次提问会将问题、最近最多 10 条会话消息、商品信息和相关资料片段发送至阿里云百炼，可能计费。确认发送？')) return;
  $('toast').hidden = true;
  const thread = active;
  const turn = {question, pending: true, text: ''};
  thread.turns.push(turn);
  thread.draft = $('question').value = '';
  threads = [thread, ...threads.filter(t => t !== thread)];
  $('messages').append(render(turn));
  navigation();
  prepare();
  bottom();
  save();
  try {
    const response = await checked(await action('/query', {arm:'R02', consent:true, session_id:thread.id, query:question, stream:true},
      {signal: AbortSignal.timeout(320000)}));
    turn.result = await readStream(response, delta => {
      turn.text += delta;
      if (active === thread) {
        $('messages').lastElementChild.querySelector('.reply').textContent = turn.text;
        bottom();
      }
    });
  } catch (err) {
    turn.error = err.name === 'Error' ? err.message : '未能取得完整回答，请检查服务后重试。';
  } finally {
    delete turn.text;
    turn.pending = false;
    if (active === thread) {
      $('messages').lastElementChild.replaceWith(render(turn));
      prepare();
      bottom();
    }
    save();
  }
}
$('question').oninput = () => {
  active.draft = $('question').value;
  prepare();
};
$('question').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault();
    $('composer').requestSubmit();
  }
};
$('composer').onsubmit = e => { e.preventDefault(); submit($('question').value.trim()); };
restore();
switchTo(active);
refresh();
