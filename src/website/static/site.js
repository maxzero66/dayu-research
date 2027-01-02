'use strict';
const $ = s => document.querySelector(s);
const BASE = $('meta[name="base-path"]')?.content || '';
const u = p => BASE + p;
const csrf = $('meta[name="csrf-token"]').content;
function safeNext(value) {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || value.includes('\\')) return null;
  if ([...value].some(c => c.charCodeAt(0) < 0x20 || c.charCodeAt(0) === 0x7f)) return null;
  try { return new URL(value, location.origin).origin === location.origin ? value : null; } catch (error) { return null; }
}
function hubLoginUrl() {
  const current = safeNext(location.pathname + location.search);
  return '/auth/login?next=' + encodeURIComponent(current || (BASE + '/'));
}
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; };
let noticeTimer;
function notice(message, kind = 'info') { const n = $('#notice'); n.textContent = message; n.classList.toggle('notice-error', kind === 'error'); n.hidden = false; clearTimeout(noticeTimer); noticeTimer = setTimeout(() => { n.hidden = true; }, 7000); }
async function api(url, value) {
  const options = value === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':csrf}, body:JSON.stringify(value)};
  const response = await fetch(url, options); const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 && url !== u('/login')) location.href = BASE !== '' ? hubLoginUrl() : u('/login');
    throw new Error(data.error || '请求失败');
  }
  return data;
}
function guard(fn) { return async event => { try { await fn(event); } catch(error) { notice(error.message, 'error'); } }; }
document.querySelectorAll('[data-close]').forEach(n => n.addEventListener('click', () => n.closest('dialog').close()));
$('#logout')?.addEventListener('click', guard(async () => { await api(u('/api/logout'),{}); location.href=u('/login'); }));
document.querySelectorAll('[data-password-toggle]').forEach(button=>button.addEventListener('click',()=>{const input=document.getElementById(button.dataset.passwordToggle);const visible=input.type==='password';input.type=visible?'text':'password';const label=visible?'隐藏密码':'显示密码';button.setAttribute('aria-label',label);button.title=label;button.setAttribute('aria-pressed',String(visible));}));
$('#password-open')?.addEventListener('click',()=>{$('#password-form').reset();$('#password-dialog').showModal();});
const tocToggle=$('.toc-toggle');
tocToggle?.addEventListener('click',()=>tocToggle.setAttribute('aria-expanded',String(tocToggle.getAttribute('aria-expanded')!=='true')));
$('.toc-links')?.addEventListener('click',event=>{if(event.target.closest('a[href^="#"]')&&matchMedia('(max-width:800px)').matches)tocToggle.setAttribute('aria-expanded','false');});
$('#password-form')?.addEventListener('submit',guard(async e=>{e.preventDefault();const f=e.target.elements;if(f.new_password.value!==f.confirmation.value)throw new Error('两次输入的新密码不一致');const submit=e.target.querySelector('[type="submit"]');submit.disabled=true;try{await api(u('/api/password'),{current_password:f.current_password.value,new_password:f.new_password.value,confirmation:f.confirmation.value});f.current_password.value=f.new_password.value=f.confirmation.value='';location.href=u('/login?password=changed');}finally{submit.disabled=false;}}));
if ($('#login-form')) {
  if(new URLSearchParams(location.search).get('password')==='changed')$('#login-note').textContent='密码已修改，请重新登录。';
  $('#login-form').addEventListener('submit',guard(async e => {e.preventDefault();const f=e.target.elements,submit=e.target.querySelector('[type="submit"]');submit.disabled=true;try{await api(u('/login'),{username:f.username.value,password:f.password.value});f.password.value='';location.href=safeNext(new URLSearchParams(location.search).get('next')) || u('/');}finally{submit.disabled=false;}}));
}
if ($('#content')) {
  let page='stocks', data=[], watchVersion='', taskData, announcementMeta=null, stocksEnabled=true, editingTask=null, currentJob=null, activeCompany=null, parentId=null;
  let requestId=null, submittedPayload=null, loadGeneration=0, viewState='loading';
  let runDrafts={}, runProtocol=null, runCompany=null;
  let runningTask=null;
  const names={activities:'公司活动',stocks:'股票列表',news:'自选股新闻',reports:'研究报告',plan:'财报日历',announcements:'公告跟踪',jobs:'执行记录',tasks:'调度任务',transcript:'电话会跨季度脉络'};
  const initialParams=new URLSearchParams(location.search);
  const requestedView=initialParams.get('view');
  const initialView=requestedView && Object.prototype.hasOwnProperty.call(names,requestedView) ? requestedView : 'stocks';
  const requestedCompany=initialParams.get('company');
  const initialCompany=(initialView==='reports'||initialView==='transcript') && requestedCompany ? requestedCompany : null;
  let pendingOpen=initialParams.get('open') || null;
  const notes={activities:'活动日期按举办地，资料新增日按北京时间。',stocks:'新登记公司自动纳入自选股新闻和公开活动资料收集。启停不影响财报下载。',news:'按信息截止日期分组，无法识别时按批次日期归档。列表时间为北京时间。',reports:'阅读业绩摘要、公司定性分析和估值报告。',plan:'按公司和实际财务期间汇总，日期采用官方公布的当地日期。可展开查看业绩公告或发布活动的依据。',announcements:'汇总持仓公告与 ETF 季报跟踪轮次；本地归档可打开已保存原件，官方链接指向披露来源。',jobs:'关闭网页不会取消任务。“运行结束”只表示执行进程已结束，交付结果和缺口请查看详情。',tasks:'由原调度 Agent 处理请求。维护是否生效、手动请求是否受理，请查看“执行记录”。',transcript:'按观察区间查看管理层的说法、行动与结果。如有季度总结，可从报告正文链接打开。'};
  const placeholders={activities:'搜索公司、活动或日期',stocks:'搜索公司、证券或事项',news:'搜索日期、公司或标题',reports:'搜索公司、证券或标题',plan:'搜索公司、证券或期间',announcements:'搜索公司、公告或日期',jobs:'搜索任务、公司或输入',tasks:'搜索任务名称或定义',transcript:'搜索公司、代码或标题'};
  const states={queued:'等待执行',running:'执行中',finished:'运行结束',failed:'失败',interrupted:'已中断，需核对',interrupted_checked:'中断已核对',dispatching:'正在投递',submitted:'已投递，待回执',unknown:'结果未核清',applied:'已生效',needs_input:'待补充'};
  function jobState(job) {
    if(job.payload.action==='schedule'){
      if(job.status==='queued')return '等待投递';
      if(job.payload.operation==='run'&&job.status==='applied')return '手动请求已受理';
    }
    return states[job.status]??job.status;
  }
  function jobContext(job) {
    if(job.payload.action!=='execute')return '';
    const first=String(job.payload.prompt||'').split('\n').map(line=>line.trim()).find(Boolean);
    if(!first)return '';
    return first.length>60?first.slice(0,60)+'…':first;
  }
  function jobTone(job) {
    if(job.status==='failed'||job.result?.error)return 'danger';
    if(job.status==='finished')return 'success';
    if(job.status==='running'||job.status==='dispatching'||job.status==='submitted')return 'info';
    if(job.status==='queued')return 'neutral';
    if(job.status==='interrupted'||job.status==='unknown'||job.status==='needs_input')return 'warning';
    if(job.status==='applied'||job.status==='interrupted_checked')return 'success';
    return 'neutral';
  }
  function activityTone(status) { return ({同版:'success',旧版:'warning',缺篇:'danger',待核:'warning'})[status] ?? 'neutral'; }
  function runnerStatus(status) { return ({completed:'已完成',failed:'失败',timeout:'超时',running:'执行中'})[status] ?? (status||'未知'); }
  function runnerTone(status) { return ({completed:'success',failed:'danger',timeout:'danger',running:'info'})[status] ?? 'neutral'; }
  const marketCodes={SSE:'SH',SZSE:'SZ',HKEX:'HK',NASDAQ:'US',NYSE:'US'};
  function marketCode(value) {
    const raw=String(value||'').trim();if(!raw)return '';
    const code=raw.toUpperCase();
    if(marketCodes[code])return marketCodes[code];
    if(['SH','SZ','HK','US','TW'].includes(code))return code;
    if(raw.includes('深圳证券交易所')||raw.includes('深')||code.includes('SZSE'))return 'SZ';
    if(raw.includes('上海证券交易所')||raw.includes('沪')||code.includes('SSE'))return 'SH';
    if(raw.includes('香港')||code.includes('HKEX')||code.includes('SEHK'))return 'HK';
    if(raw.includes('纳斯达克')||raw.includes('纽交所')||code.includes('NASDAQ')||code.includes('NYSE'))return 'US';
    if(raw.includes('台湾')||code.includes('TWSE'))return 'TW';
    return '';
  }
  function inferMarket(ticker) {
    const code=String(ticker||'').trim().toUpperCase();
    if(/^\d{5}$/.test(code))return 'HK';
    if(/^\d{6}$/.test(code)){if(/^[569]/.test(code))return 'SH';if(/^[0123]/.test(code))return 'SZ';}
    if(/^[A-Z][A-Z0-9.-]*$/.test(code))return 'US';
    return '';
  }
  function securityLabel(ticker,market) {
    const code=String(ticker||'').trim();if(!code)return '';
    const prefix=marketCode(market)||inferMarket(code);
    return prefix?prefix+':'+code:code;
  }
  function securityText(list) { return (list||[]).map(s=>securityLabel(s?.ticker,s?.market)).filter(Boolean).join(' · '); }
  function activityVerb(rows) {
    const missing=(rows||[]).some(r=>r.status==='缺篇'), old=(rows||[]).some(r=>r.status==='旧版');
    return missing&&old?'制作或更新':old?'更新':'制作';
  }
  function activityNote() {
    const base='活动日期按举办地，资料新增日按北京时间。';
    if(!$('#run-form option[value="activity"]'))return base+'尚未登记活动双语协议，仅供阅读。';
    if(data.some(r=>r.selection))return base+'选择缺篇或旧版制作或更新本地网页。';
    return base+(data.some(r=>r.status==='待核')?'待核场次需先核对资料，当前没有可制作或更新的缺篇或旧版场次。':'当前没有可制作或更新的缺篇或旧版场次。');
  }
  function button(text, fn, cls='link-button') {const b=el('button',text,cls); b.type='button';b.addEventListener('click',guard(fn));return b;}
  function link(text,url) {const a=el('a',text);a.href=url;return a;}
  function icon(name, cls='icon') {
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('class',cls);svg.setAttribute('aria-hidden','true');
    const use=document.createElementNS('http://www.w3.org/2000/svg','use');use.setAttribute('href','#i-'+name);svg.append(use);
    return svg;
  }
  function badge(text, tone='neutral', plain=false) {const n=el('span',text,'badge badge-'+tone+(plain?' plain':''));return n;}
  function summaryToggle(label) {const node=el('summary');node.append(label,icon('chevron-down','icon icon-sm chevron'));return node;}
  function summaryItem(label, value) {const item=el('div',undefined,'summary-item');item.append(el('span',label,'muted'),el('strong',value??'未知'));return item;}
  function formatDateTime(value) {
    if(!value)return '';
    const date=new Date(value);if(Number.isNaN(date.getTime()))return String(value);
    try {
      const parts=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(date).reduce((out,part)=>(out[part.type]=part.value,out),{});
      return parts.year+'-'+parts.month+'-'+parts.day+' '+parts.hour+':'+parts.minute;
    } catch (error) { return String(value); }
  }
  function table(headers, rows) {
    const wrap=el('div',undefined,'table-wrap '+page+'-table'), t=el('table');
    const head=t.createTHead().insertRow(), body=t.createTBody();
    for (const label of headers) head.append(el('th',label));
    for (const cells of rows) {
      const row=body.insertRow();
      cells.forEach((value,i)=>{
        const cell=row.insertCell();
        cell.dataset.label=headers[i];
        cell.append(value instanceof Node?value:document.createTextNode(String(value??'未知')));
      });
    }
    wrap.append(t);
    return wrap;
  }
  function documentCard(doc, heading='h2') {
    const card=el('article',undefined,'card'), title=el(heading);title.append(link(doc.display.title,doc.url));card.append(title);
    if(doc.display.subtitle)card.append(el('p',doc.display.subtitle,'document-subtitle'));
    const details=el('details',undefined,'document-details'), fields=el('dl',undefined,'document-fields');details.append(summaryToggle('详细信息'));
    for(const field of doc.display.details)fields.append(el('dt',field.label),el('dd',field.value));details.append(fields);card.append(details);return card;
  }
  function searchMatch(row) {const q=$('#search').value.trim().toLowerCase();return !q||JSON.stringify(row).toLowerCase().includes(q);}
  function configureFilters(values, {all='全部状态', label='状态筛选'}={}) {const select=$('#filter'), selected=select.value;select.hidden=values.length<2;select.setAttribute('aria-label',label);select.replaceChildren(new Option(all,''),...values.map(v=>new Option(v,v)));if(values.includes(selected))select.value=selected;else select.value='';}
  function configureSelect(select, allLabel, values) {const selected=select.value;select.hidden=values.length<2;select.replaceChildren(new Option(allLabel,''),...values.map(v=>new Option(v,v)));if(values.includes(selected))select.value=selected;else select.value='';}
  function disclosureGroups(items) {
    const groups=new Map();
    for(const item of items){
      if(!['待确认日期','待披露','到期待核查'].includes(item.status))continue;
      const supportingEvent=/电话会|电话会议|電話會|電話會議|业绩说明会|業績說明會|\bcall\b|presentation|演示|filing|申报|申報/i.test(item.target.name);
      const releaseEvent=item.target.category==='event'&&!supportingEvent&&/(?:业绩|業績)(?:公布|公告|发布|發布)|(?:财报|财务|財報|財務)(?:公布|发布|發布)|(?:earnings|results)\s+(?:announcement|release)/i.test(item.target.name);
      if(item.target.category!=='R'&&!releaseEvent)continue;
      const key=JSON.stringify([item.company.directory,item.period.fiscal_year,item.period.fiscal_period]);
      if(!groups.has(key))groups.set(key,{key,company:item.company,period:item.period,items:[]});
      groups.get(key).items.push(item);
    }
    for(const group of groups.values()){
      const reports=group.items.filter(item=>item.target.category==='R'&&item.planned_release.date!==null);
      const events=group.items.filter(item=>item.target.category==='event'&&item.planned_release.date!==null);
      // An event on another date can describe an independent market arrangement.
      // Keep that disagreement visible rather than assigning one market's R date to it.
      const dates=[...new Set([...reports,...events].map(item=>item.planned_release.date))];
      group.date=dates.length===1?dates[0]:null;
      group.dateLabel=dates.length>1?'日期待核实':'日期待定';
      group.sources=[...reports,...events].flatMap(item=>item.links);
      group.securities=[...new Map(group.items.flatMap(item=>item.company.securities).map(security=>[JSON.stringify([security.market,security.ticker]),security])).values()];
    }
    return [...groups.values()].sort((a,b)=>Number(a.date===null)-Number(b.date===null)||(a.date??'').localeCompare(b.date??'')||a.company.name.localeCompare(b.company.name,'zh-CN')||a.key.localeCompare(b.key));
  }
  function disclosureRow(group) {
    const company=el('div',group.company.name);
    company.append(el('span',securityText(group.securities),'muted'),el('span',group.period.fiscal_year+' '+group.period.fiscal_period,'muted'));
    const when=el('div',undefined,'plan-date');
    if(group.date){
      const [year,month,day]=group.date.split('-'),text=year+'年'+Number(month)+'月'+Number(day)+'日';
      const source=group.sources.find(ref=>/^https?:\/\//.test(ref.url??''));
      if(source){const date=link(text,source.url);date.title='查看财报发布日期的官方来源';when.append(date);}else when.textContent=text;
    } else {when.textContent=group.dateLabel;when.classList.add('muted');}
    const details=el('details',undefined,'plan-details');details.append(summaryToggle('披露依据（'+group.items.length+'项）'));
    for(const item of group.items){
      const section=el('section',undefined,'plan-item'), fields=el('dl',undefined,'document-fields');
      section.append(el('h3',item.target.name));
      const values=[['计划标识',item.id],['资料或事件类别',item.target.category],['公司',item.company.name],
        ['证券与市场（身份）',securityText(item.company.securities)],
        ['实际财务期间',item.period.fiscal_year+' '+item.period.fiscal_period],['期间结束日',item.period.period_end??'未知'],
        ['原计划日期',item.planned_release.date??'日期未确认'],['原时间',item.planned_release.time_text??'时间未确认'],
        ['原时区',item.planned_release.timezone??'时区未确认'],['状态',item.status],['最近核查',item.last_checked_at]];
      if(item.period.label)values.push(['期间原表述',item.period.label]);
      if(item.notes)values.push(['说明',item.notes]);
      for(const [name,value] of values)fields.append(el('dt',name),el('dd',value));
      const sources=el('dd');for(const ref of item.links){const p=el('p');p.append(ref.url?link(ref.label,ref.url):el('span',ref.label));sources.append(p);}
      fields.append(el('dt','来源'),sources);section.append(fields);details.append(section);
    }
    when.append(details);
    return [company,when];
  }
  function setViewState(value){viewState=value;for(const name of ['#search','#filter','#add'])$(name).disabled=value!=='ready';}
  const emptyMessages = {
    stocks:'暂无启用的公司。',
    plan:'暂无待跟进的财报发布日期。',
    announcements:'暂无公告跟踪记录。',
    news:'暂无自选股新闻。',
    reports:'暂无研究报告。',
    transcript:'暂无电话会跨季度脉络。',
    jobs:'暂无执行记录。',
    tasks:'暂无调度任务。'
  };
  const chosen = new Set();
  let warnings=[], runActivities=null;
  const activityLabel = row => [row.company, row.event_date || '日期待核', row.title].join(' · ');
  function activityLink(label,url) {
    const a=link(label,url);
    a.target='_blank';a.rel='noopener';a.className='external-link';
    a.append(icon('external','icon icon-sm'));
    return a;
  }
  function showActivities(content) {
    const kind=$('#activity-kind').hidden?'':$('#activity-kind').value, status=$('#filter').hidden?'':$('#filter').value;
    const order=$('#activity-date').hidden?(data.some(r=>r.latest_added_date)?'latest_added_date':'event_date'):$('#activity-date').value;
    const query=$('#search').value.trim().toLowerCase();
    const rows=data.filter(r=>(!kind || r.category===kind) && (!status || r.status===status)
      && [activityLabel(r),r.display_name,r.ticker,r.latest_added_date].join(' ').toLowerCase().includes(query))
      .sort((a,b)=>(b[order]||'').localeCompare(a[order]||''));
    for(const warning of warnings)content.append(el('p',warning,'error'));
    if (!data.length) {
      if(!warnings.length) content.append(el('p','暂无已收录的公司活动。','empty'));
      return;
    }
    const bar=el('div',undefined,'activity-bar row-actions');
    const selected=()=>data.filter(r=>chosen.has(r));
    const start=button('制作所选',()=>openRun('activity',null,null,selected()),'primary');
    const clear=button('清空选择',()=>{chosen.clear();show();});
    function update(){
      start.textContent=activityVerb(selected())+'所选（'+chosen.size+'）';
      start.disabled=!chosen.size;
      clear.hidden=!chosen.size;
    }
    const missing=rows.filter(r=>r.status==='缺篇');
    const counts=['缺篇','旧版','待核'].map(s=>[s,rows.filter(r=>r.status===s).length]).filter(([,n])=>n).map(([s,n])=>s+' '+n+' 场');
    bar.append(el('span',[rows.length+' 场',...counts].join(' · '),'muted'));
    if($('#run-form option[value="activity"]')){
      if(data.some(r=>r.selection)){
        if(missing.length)bar.append(button('选择当前缺篇',()=>{chosen.clear();for(const r of missing)chosen.add(r);show();}));
        bar.append(clear,start);
        update();
      }
    }else bar.append(el('span','尚未登记活动双语协议，仅供阅读。','muted'));
    if(data.some(r=>r.page||r.pages?.length))bar.append(activityLink('活动报告库',u('/public-events/index.html')));
    content.append(bar);
    if(!rows.length){content.append(el('p','没有匹配的活动。','empty'));return;}
    content.append(table(['公司 / 活动日期','场次 / 资料','活动网页'],rows.map(r=>{
      const company=el('div'), label=el('label',undefined,'activity-company');
      const canMake=r.selection && $('#run-form option[value="activity"]');
      if(canMake){
        const box=el('input');box.type='checkbox';box.checked=chosen.has(r);
        box.setAttribute('aria-label','选择 '+activityLabel(r));
        box.addEventListener('change',()=>{if(box.checked)chosen.add(r);else chosen.delete(r);update();});
        label.append(box);
      }
      label.append(el('strong',r.company));
      company.append(label,el('span',[r.security||securityLabel(r.ticker,r.market),r.event_date||'日期待核'].filter(Boolean).join(' · '),'muted'));
      const event=el('div');
      event.append(el('span',r.category,'activity-tag'),el('span',r.title));
      const detail=el('details'), types={reading:'原稿',bilingual:'对照稿',audio:'录音',attachment:'附件'};
      const kinds=[...new Set(r.materials.map(m=>types[m.kind]))];
      detail.append(summaryToggle((kinds.join(' · ')||'资料')+' · 新增 '+(r.latest_added_date||'日期待核')));
      for(const m of r.materials){
        const line=el('p');line.append(m.url?activityLink(m.label,m.url):el('span',m.label+'（未开放）'));detail.append(line);
      }
      if(r.limitations)detail.append(el('p',r.limitations,'muted'));
      event.append(detail);
      const actions=el('div',undefined,'activity-actions');
      actions.append(badge(r.status, activityTone(r.status)));
      if(r.page)actions.append(activityLink(r.status==='旧版'?'阅读旧版':'阅读',u('/public-events/'+encodeURIComponent(r.page))));
      r.pages?.forEach((p,i)=>{
        const action=p.status==='旧版'?'阅读旧版':'阅读';
        actions.append(activityLink(action+' '+(i+1)+' · '+p.title,u('/public-events/'+encodeURIComponent(p.html))));
      });
      if(canMake)actions.append(button(r.status==='缺篇'?'制作活动网页':'更新活动网页',()=>openRun('activity',null,null,[r])));
      if(r.reason)actions.append(el('span',r.reason,'muted'));
      return [company,event,actions];
    })));
  }
  for(const id of ['#activity-kind','#activity-date'])$(id).addEventListener('change',show);
  function showAnnouncements(content, category) {
    const meta=announcementMeta||{}, rows=data.filter(r=>(!category||r.category===category)&&searchMatch(r));
    for(const warning of (meta.warnings||[]))content.append(el('p',warning,'error'));
    const bar=el('div',undefined,'summary-bar');
    const windowText=meta.window_start||meta.window_end?[formatDateTime(meta.window_start),formatDateTime(meta.window_end)].filter(Boolean).join(' 至 '):'暂无';
    bar.append(summaryItem('最近核查',formatDateTime(meta.updated_at)||'暂无'),summaryItem('覆盖窗口',windowText),summaryItem('累计公告',(meta.items?.length||0)+' 条'),summaryItem('覆盖对象',(meta.coverage?.length||0)+' 个'));
    content.append(bar);
    if(!data.length)content.append(el('p','暂无公告跟踪记录。','empty'));
    else if(!rows.length)content.append(el('p','没有符合筛选条件的公告。','empty'));
    else content.append(table(['公司 / 日期','公告','来源 / 归档'],rows.map(r=>{
      const company=el('div',r.company||'未标注');
      company.append(el('span',[marketCode(r.market),r.official_date].filter(Boolean).join(' · '),'muted'));
      const doc=el('div');
      doc.append(el('span',r.category,'activity-tag'),el('span',r.title));
      if(r.document_id)doc.append(el('span',r.document_id,'muted'));
      const actions=el('div',undefined,'activity-actions');
      if(r.local_url)actions.append(activityLink('本地归档',r.local_url));
      if(r.official_url)actions.append(activityLink('官方原文',r.official_url));
      if(!actions.childNodes.length)actions.append(el('span','无链接','muted'));
      return [company,doc,actions];
    })));
    if(meta.coverage?.length){
      const coverage=el('details',undefined,'announcement-coverage');
      coverage.append(summaryToggle('核查覆盖（'+meta.coverage.length+' 个对象）'));
      coverage.append(table(['对象','最近核查','最新公告'],meta.coverage.map(row=>{
        const latest=row.latest_seen||{};
        return [row.name,formatDateTime(row.checked_until)||'未知',[latest.date,latest.title].filter(Boolean).join(' · ')||'无记录'];
      })));
      content.append(coverage);
    }
    if(meta.gaps?.length){
      const gaps=el('details',undefined,'announcement-gaps');
      gaps.append(summaryToggle('缺口与阻塞（'+meta.gaps.length+' 项）'));
      for(const gap of meta.gaps)gaps.append(el('p',String(gap)));
      content.append(gaps);
    }
  }
  function show() {
    if(viewState!=='ready')return;
    const content=$('#content');content.replaceChildren();
    const filter=$('#filter').hidden?'':$('#filter').value;
    if(page==='activities')return showActivities(content);
    if(page==='announcements')return showAnnouncements(content, filter);
    let rows=data.filter(searchMatch);
    if (!data.length && emptyMessages[page]) {
      const message = page==='stocks' && !stocksEnabled ? '暂无停用的公司。' : emptyMessages[page];
      content.append(el('p',message,'empty'));
      return;
    }
    if(page==='jobs') {
      if(filter)rows=rows.filter(x=>jobState(x)===filter);
    }
    if(!rows.length) {
      content.append(el('p',data.length?'没有符合筛选条件的记录。':'当前没有可展示的记录。','empty'));
      return;
    }
    if(page==='stocks') {
      const available = new Set(Array.from($('#run-form').elements.protocol.options, option => option.value));
      const shortcuts = [
        ['download', '下载财报'],
        ['transcript', '译稿与季度总结'],
      ].filter(([protocol]) => available.has(protocol));
      content.append(table(['公司 / 证券提示','跟踪状态','跨季度脉络','快捷任务'],rows.map(c => {
        const company = el('div', c.display_name);
        if (c.securities.length) company.append(el('span', securityText(c.securities), 'muted'));
        const status = el('div', undefined, 'status-cell');
        status.append(badge(c.enabled ? '启用' : '停用', c.enabled ? 'success' : 'neutral'));
        if (watchVersion) status.append(button(c.enabled ? '停用' : '重新启用', () => toggleCompany(c, watchVersion), c.enabled ? 'link-button danger' : 'link-button'));
        const timeline = el('div', undefined, 'row-actions');
        timeline.append(button('查看脉络', () => load('transcript', c.company_id)));
        if (available.has('transcript_timeline')) timeline.append(button('发起梳理', () => openRun('transcript_timeline', c)));
        const actions = el('div', undefined, 'row-actions');
        for (const [protocol, label] of shortcuts) actions.append(button(label, () => openRun(protocol, c)));
        return [company, status, timeline, actions];
      })));
    } else if(['news','reports','transcript'].includes(page)) {
      const grid=el('div',undefined,'document-grid');
      if(page==='news') {
        const groups=new Map();for(const doc of rows){const key=doc.display.group_date??'unknown';if(!groups.has(key))groups.set(key,[]);groups.get(key).push(doc);}
        for(const documents of groups.values()){const section=el('section',undefined,'document-group');section.append(el('h2',documents[0].display.group_label));const groupGrid=el('div',undefined,'document-grid');for(const doc of documents)groupGrid.append(documentCard(doc,'h3'));section.append(groupGrid);content.append(section);}
      } else if(page==='reports') {
        const groups=new Map();for(const doc of rows){const key=doc.display.version_group??('file:'+doc.path);if(!groups.has(key))groups.set(key,[]);groups.get(key).push(doc);}
        for(const documents of groups.values()){const card=documentCard(documents[0]);if(documents.length>1){const history=el('details',undefined,'report-history');history.append(summaryToggle('历史版本（'+(documents.length-1)+'）'));for(const doc of documents.slice(1))history.append(documentCard(doc,'h3'));card.append(history);}grid.append(card);}
        content.append(grid);
      } else { for(const doc of rows)grid.append(documentCard(doc));content.append(grid); }
    } else if(page==='plan') {
      content.append(table(['公司','财报发布日期'],rows.map(disclosureRow)));
    } else if(page==='jobs') {
      content.append(table(['任务','提交时间','状态','详情'],rows.map(x=>{
        const label=el('div');
        const kind=x.payload.action==='schedule'?(x.payload.operation==='run'?'立即执行 · ':'')+x.payload.task:$('#run-form').elements.protocol.querySelector('option[value="'+x.payload.protocol+'"]')?.textContent??x.payload.protocol;
        label.append(kind);
        const context=jobContext(x);
        if(context)label.append(el('span',context,'muted'));
        return [label,formatDateTime(x.created),badge(jobState(x),jobTone(x)),button('查看',()=>showJob(x))];
      })));
    } else if(page==='tasks') {
      const status=taskData.recorded, summaryBar=el('div',undefined,'summary-bar');
      if(status.mode==='runner'){
        const states=data.map(x=>x.runner).filter(Boolean);
        const failed=states.filter(x=>['failed','timeout'].includes(x.status)).length;
        const latest=states.map(x=>x.finished_at||x.last_success_at).filter(Boolean).sort().pop();
        summaryBar.append(summaryItem('最近执行',states.length+'/'+data.length+' 个任务 · 失败 '+failed),summaryItem('最近完成',formatDateTime(latest)||'暂无'),summaryItem('调度连接',taskData.connection.message));
      } else {
        summaryBar.append(summaryItem('调度状态',status.status),summaryItem('下次唤醒（记录）',status.next_wake),summaryItem('调度连接',taskData.connection.message));
      }
      content.append(summaryBar);
      const cron=el('details'), summary=summaryToggle('当前触发配置');cron.append(summary,el('pre',taskData.crontab));content.append(cron);
      content.append(table(['任务','最近运行','操作'],rows.map(x=>{
        const run=x.runner, info=el('div',undefined,'task-run');
        if(run){
          info.append(badge(runnerStatus(run.status),runnerTone(run.status)));
          if(run.finished_at)info.append(el('span',formatDateTime(run.finished_at)));
          if(run.last_processed_trigger)info.append(el('span','触发 '+formatDateTime(run.last_processed_trigger),'muted'));
          if(run.run_id)info.append(el('span',run.run_id,'muted'));
          if(run.consecutive_failures)info.append(el('span','连续失败 '+run.consecutive_failures+' 次','muted'));
        } else info.append(el('span','暂无运行记录','muted'));
        const actions=el('div',undefined,'row-actions');const runButton=button('立即执行',()=>openTaskRun(x));runButton.disabled=!taskData.available;actions.append(button('查看 / 修改',()=>editTask(x)),runButton);return [x.name,info,actions];
      })));
    }
  }
  async function load(next=page, company=next===page?activeCompany:null) {
    const generation=++loadGeneration, target=next;if(target!==page||company!==activeCompany)$('main').scrollTop=0;setViewState('loading');data=[];
    page=target;activeCompany=company;$('#page-title').textContent=names[target];$('#page-note').textContent=notes[target];$('#run-open').hidden=target==='tasks'||target==='activities'||target==='announcements';
    chosen.clear();warnings=[];
    $('#activity-kind').hidden=$('#activity-date').hidden=target!=='activities';
    if(target!=='activities')$('#activity-kind').value='';
    $('#search').placeholder=placeholders[target]??'搜索公司、证券或事项';
    $('#filter').hidden=!['stocks','activities','announcements','jobs'].includes(target);$('#add').hidden=target!=='tasks';$('#search').value='';
    document.querySelectorAll('[data-page]').forEach(n=>n.setAttribute('aria-current',n.dataset.page===target?'page':'false'));
    $('#content').replaceChildren(el('p','正在读取…','empty'));
    try {
      const routes={activities:u('/api/activities'),stocks:stocksEnabled?u('/api/companies'):u('/api/companies?enabled=false'),plan:u('/api/plan'),announcements:u('/api/announcements'),jobs:u('/api/jobs'),tasks:u('/api/tasks')};
      const value=await api(routes[target]??u('/api/documents/'+target+(company?'?company='+encodeURIComponent(company):'')));
      if(generation!==loadGeneration)return;
      if(target==='stocks'){
        data=value.value.companies;
        watchVersion=value.editable ? value.version : null;
        $('#filter').setAttribute('aria-label','状态筛选');
        $('#filter').replaceChildren(new Option('已启用','enabled'), new Option('已停用','disabled'));
        $('#filter').value=stocksEnabled?'enabled':'disabled';
        $('#page-note').textContent = (stocksEnabled?'已启用':'已停用')+' '+data.length+' 家。'+
          (watchVersion ? notes.stocks : '自定义名单只读。这里的状态仅供查看，任务使用共用的停用设置。')+
          (value.unmatched_count ? ' 另有 '+value.unmatched_count+' 个停用名称未匹配登记。' : '');
      }
      else if(target==='activities'){
        data=value.items;warnings=value.warnings;
        $('#page-note').textContent=activityNote();
        configureFilters([...new Set(data.map(x=>x.status))]);
        configureSelect($('#activity-kind'),'全部类型',[...new Set(data.map(x=>x.category).filter(Boolean))]);
        const showSort=data.length>=2 && data.some(r=>r.event_date) && data.some(r=>r.latest_added_date);
        $('#activity-date').hidden=!showSort;
        if(!showSort)$('#activity-date').value='event_date';
      }
      else if(target==='plan'){data=disclosureGroups(value.items);$('#page-note').textContent=notes[target]+(value.updated_at?' 更新于 '+formatDateTime(value.updated_at):'');configureFilters([]);}
      else if(target==='announcements'){announcementMeta=value;data=value.items;configureFilters([...new Set(data.map(x=>x.category))],{all:'全部类别',label:'类别筛选'});}
      else if(target==='jobs'){data=value;configureFilters([...new Set(data.map(jobState))]);}
      else if(target==='tasks'){taskData=value;data=value.items;configureFilters([]);if(value.recorded?.mode==='runner')$('#page-note').textContent='任务定义与触发配置来自任务配置；最近运行状态由定时任务执行器记录提供。';}
      else {data=value;configureFilters([]);}
      if(activeCompany)$('#page-note').textContent+=' 当前按公司筛选：'+activeCompany+'，点左侧栏目可查看全部。';
      setViewState('ready');show();
    } catch(error){if(generation!==loadGeneration)return;setViewState('error');data=[];$('#content').replaceChildren(el('p',error.message,'error'));}
  }
  async function toggleCompany(company, version) {
    const action = company.enabled ? '停用' : '重新启用';
    if(!confirm('确认'+action+'“'+company.display_name+'”的自选股新闻和公开活动资料收集？从下一轮生效，已开始的任务和财报下载不受影响。'))return;
    await api(u('/api/companies'),{name:company.company_id,enabled:!company.enabled,version});
    notice('已'+action+'“'+company.display_name+'”');
    if(page==='stocks')await load('stocks');
  }
  $('#add').addEventListener('click',()=>editTask());
  function beginRequest(){
    // getRandomValues also works on a plain HTTP LAN origin.
    const bytes=crypto.getRandomValues(new Uint8Array(16));
    bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
    const hex=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
    requestId=[hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
    submittedPayload=null;
  }
  async function submitJob(payload){const serialized=JSON.stringify(payload);if(submittedPayload && submittedPayload!==serialized){beginRequest();payload.id=requestId;}submittedPayload=JSON.stringify(payload);return api(u('/api/jobs'),payload);}
  function initialRunPrompt(company){
    if (!company) return '';
    const securities = company.securities.map(s => securityLabel(s.ticker, s.market)).join('、');
    return '公司：' + company.display_name + (securities ? '（' + securities + '）' : '');
  }
  function showRunInputHelp(form) {
    const continuing = parentId !== null;
    $('#run-title').textContent = continuing ? '补充 / 继续原任务' : '发起研究任务';
    form.prompt.placeholder = continuing ? '如有补充，填写要调整的要求' : '输入公司名称或证券代码';
    $('#run-input-note').textContent = continuing
      ? '沿用原任务已核定的范围、信息截止和时区，接着上次的进度执行。如需调整，请写明变更。'
      : '一般只需填写公司名称或证券代码。你明确填写的要求优先，其余按所选协议的默认输入执行。预填的多地证券仅用于识别公司。';
    const guide = $('#run-protocol-note');
    guide.textContent = continuing ? '' : (form.protocol.selectedOptions[0]?.dataset.guide ?? '');
    guide.hidden = !guide.textContent;
  }
  function openRun(protocol=null, company=null, parent=null, activities=null) {
    beginRequest();
    parentId = parent?.id ?? null;
    const form = $('#run-form');
    form.reset();
    const fields = form.elements;
    if (protocol) fields.protocol.value = protocol;
    runActivities=activities;
    fields.protocol.disabled = !!parent || !!activities;
    const list=$('#run-activities');
    list.replaceChildren();list.hidden=!activities;
    const submit=form.querySelector('button.primary');
    submit.disabled=!!activities && submit.dataset.ready!=='yes';
    fields.prompt.required=!activities;
    runDrafts = Object.create(null);
    runProtocol = fields.protocol.value;
    runCompany = company;
    fields.prompt.value = parent ? '继续原任务。补充说明：\n' : initialRunPrompt(company);
    showRunInputHelp(fields);
    if(activities){
      const verb=activityVerb(activities);
      $('#run-title').textContent=verb+'活动网页 · '+activities.length+' 场';
      for(const row of activities)list.append(el('li',activityLabel(row)));
      fields.prompt.placeholder='可补充资料要求或范围限制（选填）';
      $('#run-input-note').textContent='仅处理以上场次，'+verb+'本地网页，中文原文直接保留，英文逐段翻译。对外发布需另行授权。';
    }
    $('#run-dialog').showModal();
  }
  $('#run-form').elements.protocol.addEventListener('change', () => {
    const fields = $('#run-form').elements;
    runDrafts[runProtocol] = fields.prompt.value;
    runProtocol = fields.protocol.value;
    fields.prompt.value = runDrafts[runProtocol] ?? initialRunPrompt(runCompany);
    showRunInputHelp(fields);
  });
  $('#run-open').addEventListener('click',()=>openRun());
  $('#run-form').addEventListener('submit',guard(async e=>{e.preventDefault();const f=e.target.elements;const payload={id:requestId,action:'execute',protocol:f.protocol.value,prompt:f.prompt.value};if(parentId)payload.parent_id=parentId;
    if(runActivities){
      payload.activities=runActivities.map(row=>row.selection);
      if(!payload.prompt.trim())payload.prompt='为所选场次'+activityVerb(runActivities)+'本地网页，中文原文直接保留，英文逐段翻译。';
    }
    const submit=e.target.querySelector('button.primary');
    submit.disabled=true;
    try{await submitJob(payload);}catch(error){$('#run-input-note').textContent=error.message;return;}finally{submit.disabled=false;}
    $('#run-dialog').close();notice('请求已保存');await load('jobs');}));
  function editTask(task=null){editingTask=task;beginRequest();const f=$('#task-form');f.reset();f.elements.task.value=task?.name??'';f.elements.task.readOnly=!!task;f.elements.definition.value=task?.definition??'';f.elements.schedule.value=task?taskData.crontab:'';$('#task-delete').hidden=!task;$('#task-title').textContent=task?'修改调度任务':'新增调度任务';f.querySelector('button.primary').disabled=!taskData.available;$('#task-delete').disabled=!taskData.available;$('#task-dialog').showModal();}
  async function saveTask(operation){const f=$('#task-form').elements;const job=await submitJob({id:requestId,action:'schedule',operation,task:f.task.value,definition:f.definition.value,schedule:f.schedule.value,version:editingTask?.version??taskData.version});$('#task-dialog').close();notice('维护请求 · '+jobState(job));await load('jobs');}
  $('#task-form').addEventListener('submit',guard(async e=>{e.preventDefault();await saveTask(editingTask?'update':'create');}));
  $('#task-delete').addEventListener('click',guard(async()=>{if(confirm('确认请求删除该任务？生效后将停止后续触发，取消尚未派发的手动请求。已派发的任务继续执行，历史记录保留。'))await saveTask('delete');}));
  const manualForm=$('#task-run-form');
  const manualError=$('#task-run-error');
  function showManualError(message) {
    manualError.textContent=message;
    manualError.hidden=false;
  }
  function updateScope() {
    manualError.hidden=true;
    const {mode,scope}=manualForm.elements;
    const limited=mode.value==='limited';
    $('#scope-label').hidden=!limited;
    scope.disabled=!limited;
    scope.required=limited;
    scope.setCustomValidity('');
  }
  function openTaskRun(task) {
    runningTask=task;
    beginRequest();
    manualForm.reset();
    updateScope();
    $('#task-run-name').textContent=task.name;
    $('#task-run-dialog').showModal();
  }
  manualForm.elements.mode.addEventListener('change',updateScope);
  manualForm.elements.scope.addEventListener('input',()=>manualForm.elements.scope.setCustomValidity(''));
  manualForm.addEventListener('submit',guard(async e=>{
    e.preventDefault();
    const submit=manualForm.querySelector('[type="submit"]');
    const {mode,scope}=manualForm.elements;
    if(submit.disabled||!mode.value)return;
    manualError.hidden=true;
    const text=scope.value.trim();
    if(mode.value==='limited'&&(!text||text==='whole')){
      scope.setCustomValidity('请写明具体限制。执行整项请在上方明确选择。');
      scope.reportValidity();
      return;
    }
    const payload={id:requestId,action:'schedule',operation:'run',task:runningTask.name,
      version:runningTask.version,scope:mode.value==='whole'?'whole':text};
    if(submittedPayload && submittedPayload!==JSON.stringify(payload)){
      return showManualError('上次提交结果待核对。请先查执行记录，确认后重新发起不同范围的请求。');
    }
    submit.disabled=true;
    try {
      let job;
      try { job=await submitJob(payload); }
      catch(error) { showManualError(error.message); return; }
      $('#task-run-dialog').close();
      notice('提交结果 · '+jobState(job));
      await load('jobs');
    } finally { submit.disabled=false; }
  }));
  function manualInput(payload) {
    const scope=payload.scope==='whole'?'按任务定义执行整项':payload.scope||'旧请求未记录范围，请核对原授权';
    return '立即执行：'+payload.task+'\n本次执行范围：'+scope;
  }
  function showJob(job) {
    currentJob=job;
    const n=$('#job-content'), result=job.result, execute=job.payload.action==='execute';
    n.replaceChildren(badge(jobState(job),jobTone(job)));
    if(job.payload.operation==='run')n.append(el('p','“手动请求已受理”表示原调度已登记请求。实际执行进度和结果请查原调度记录。','meta'));
    if(job.receipt_error)n.append(el('p',job.receipt_error,'error'));
    if(result) {
      const answer=result.runner?.final_answer;
      if(execute && result.error)n.append(el('p','失败原因：'+result.error,'error'));
      const message=execute ? result.message : result.error ?? result.message;
      const text=execute && answer?.trim() ? answer : result.summary ?? message;
      if(text)n.append(el('pre',text));
      const meta=[];
      if(result.exit_code!=null)meta.push((execute?'外层退出码：':'实际退出码：')+result.exit_code);
      if(execute && result.runner?.runtime_exit_code!=null)meta.push('原生退出码：'+result.runner.runtime_exit_code);
      if(result.elapsed_seconds!=null)meta.push('耗时：'+Math.round(result.elapsed_seconds)+'秒');
      if(meta.length)n.append(el('p',meta.join(' · '),'meta'));
    }
    if(job.payload.activities)n.append(el('pre',job.payload.activities.map(activityLabel).join('\n')));
    const prompt=el('details');prompt.append(summaryToggle('本次输入'),el('pre',job.payload.prompt??job.payload.definition??manualInput(job.payload)));n.append(prompt);
    if(job.status==='interrupted')n.append(button('确认原执行已结束',async()=>{if(!confirm('请先核对原执行进程已经结束，且已记录其实际副作用。确认后才恢复后续队列；不会重派原请求。'))return;await api(u('/api/jobs/'+job.id+'/reconcile'),{confirmed:true});$('#job-dialog').close();await load('jobs');}));
    if(execute&&['finished','failed','interrupted_checked'].includes(job.status))n.append(button('补充 / 继续',()=>{$('#job-dialog').close();openRun(job.payload.protocol,null,job);}));
    const logs=el('div',undefined,'log-actions');logs.id='job-log-actions';
    for(const channel of ['stdout','stderr','events.jsonl','runtime.stderr'])logs.append(button('查看 '+channel,()=>loadLog(job.id,channel),'log-button'));
    n.append(logs);$('#job-dialog').showModal();
  }
  async function loadLog(id,channel){let offset=0;const pre=el('pre','');$('#job-content').append(pre);for(;;){const value=await api(u('/api/jobs/'+id+'/log?channel='+channel+'&offset='+offset));pre.textContent+=value.text;offset=value.next_offset;if(value.eof)break;}}
  document.querySelectorAll('[data-page]').forEach(n=>n.addEventListener('click',()=>{
    load(n.dataset.page,null);
    history.replaceState(null,'',u('/')+'?view='+n.dataset.page);
  }));
  $('#refresh').addEventListener('click',()=>load());$('#search').addEventListener('input',show);$('#filter').addEventListener('change',()=>{
    if(page!=='stocks')return show();
    stocksEnabled=$('#filter').value==='enabled';
    load('stocks');
  });
  async function findOpenDocument(open, currentData) {
    if (typeof open !== 'string' || !open.endsWith('.md')) return null;
    const matches = list => Array.isArray(list) ? list.find(item => item && typeof item.path === 'string' && item.path === open && item.path.endsWith('.md')) : null;
    let found = (page === 'reports' || page === 'transcript') ? matches(currentData) : null;
    if (found) return found;
    for (const kind of ['reports', 'transcript']) {
      try {
        found = matches(await api(u('/api/documents/' + kind)));
        if (found) return found;
      } catch (error) { /* try the next document list */ }
    }
    return null;
  }
  async function handleOpen(open) {
    pendingOpen = null;
    const found = await findOpenDocument(open, data);
    const params = new URLSearchParams(location.search);
    params.delete('open');
    const query = params.toString();
    history.replaceState(null, '', u('/') + (query ? '?' + query : ''));
    if (found) { window.location.assign(found.url); return; }
    notice('未找到对应的文档，已停留在当前页面。');
  }
  (async () => {
    await load(initialView, initialCompany);
    if (pendingOpen) await handleOpen(pendingOpen);
  })();
}
