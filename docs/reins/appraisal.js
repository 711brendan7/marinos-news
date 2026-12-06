// 金額は万円。上限は、購入額に比例する費用も含めて逆算した後、万円単位で切り下げる。
const Appraisal = (() => {
  const target = 300;
  const storageKey = 'reins_appraisal_v1';
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(storageKey) || '{}') || {}; } catch (_) {}
  const markets = new Map();
  let estimates = new WeakMap();
  let filter = 'all';
  let maxDiscount = 15;
  let editing = null;
  const money = n => n.toLocaleString('ja-JP', {maximumFractionDigits:1}) + '万円';
  const modeNames = {condo:'区分再販', house:'改修再販', land:'土地再販', demolish:'解体・土地再販', other:'個別査定'};
  function modes(p) {
    if (/区分|マンション/.test(p.ptype)) return ['condo'];
    if (/戸建/.test(p.ptype)) return ['house','demolish'];
    if (/土地/.test(p.ptype)) return ['land'];
    return ['other'];
  }
  const norm = s => String(s || '').normalize('NFKC').replace(/\s/g, '');
  function marketKey(p, mode) {
    if (!p.address || mode === 'other') return '';
    return mode === 'condo' ? (p.buildingName ? '区分|' + norm(p.address) + '|' + norm(p.buildingName) : '') :
      (mode === 'house' ? '戸建|' : '土地|') + norm(p.address);
  }
  function size(p, mode) {
    return mode === 'house' ? p.building_m2 : mode === 'condo' ? p.unitArea : p.land_m2;
  }
  function recent(ts) {
    const age = Date.now() - ts;
    return ts > 0 && age >= 0 && age <= 730 * 86400000;
  }
  function confirmedTrade(p, mode, v) {
    if (!v?.tradeId || !v.tradePrice || !v.tradeArea || !v.tradeDate) return null;
    const ts = Date.parse(v.tradeDate + 'T00:00:00+09:00');
    if (!recent(ts)) return null;
    return {key:v.tradeId, area:Number(v.tradeArea), land:Number(v.tradeLand)||0, sold:true, rank:3,
      price:Number(v.tradePrice), ts, owner:p.key, mode, condition:v.tradeNote || ''};
  }
  function examples(p, mode, settings) {
    const subjectSize = size(p, mode);
    const units = new Map();
    if (!(subjectSize > 0)) return [];
    const key = marketKey(p,mode);
    if (!key) return [];
    const own = confirmedTrade(p,mode,settings);
    const pool = (markets.get(key) || []).filter(e=>e.owner!==p.key || e.mode!==mode);
    if (own) pool.push(own);
    for (const e of pool) {
      if (e.key === p.key || !recent(e.ts) || e.area < subjectSize * .75 || e.area > subjectSize * 1.25) continue;
      if (mode === 'house' && (!(p.land_m2 > 0 && e.land > 0) || Math.abs(e.land / p.land_m2 - 1) > .25)) continue;
      // 同じ住戸の再掲を別事例に数えない。部屋を識別できない場合は同面積を保守的にまとめる。
      if (!e.sold && Math.abs(e.area - subjectSize) < .015) continue;
      const fingerprint = e.area.toFixed(2);
      const prev = units.get(fingerprint);
      if (!prev || e.rank > prev.rank || (e.rank === prev.rank && e.ts > prev.ts)) units.set(fingerprint, e);
    }
    const distinct = [...units.values()];
    const bestRank = distinct.reduce((max,e)=>Math.max(max,e.rank),0);
    return distinct.filter(e => e.rank === bestRank).sort((a,b) => b.ts-a.ts).slice(0,6);
  }
  function buildIndex(props) {
    markets.clear();
    for (const p of props) {
      const mode = modes(p)[0], key = marketKey(p, mode), area = size(p, mode);
      if (!key || !(area > 0)) continue;
      const sold = p.soldPrice > 0 && recent(p.soldTs);
      if (!sold && (!recent(p.ts) || !(p.price_man > 0))) continue;
      const rank = sold ? 3 : p.reinsOrder===99999 || /成約|停止|終了|取下/.test(p.tradeStatus) ? 1 : 2;
      if (!markets.has(key)) markets.set(key, []);
      markets.get(key).push({key:p.key, area, land:p.land_m2, sold, rank, price:sold ? p.soldPrice : p.price_man,
        ts:sold ? p.soldTs : p.ts, floor:p.floor, condition:p.condition, station:p.station});
    }
    for (const p of props) {
      for (const mode of modes(p)) {
        const e=confirmedTrade(p,mode,saved[p.key]?.[mode]);
        const key=marketKey(p,mode);
        if (key && e) {
          if (!markets.has(key)) markets.set(key,[]);
          markets.get(key).push(e);
        }
      }
    }
    estimates = new WeakMap();
  }
  function defaults(mode) {
    return {tradeId:'',tradePrice:'',tradeArea:'',tradeLand:'',tradeDate:'',tradeNote:'',resale:'', reference:'', source:'手動査定', sourceDate:'', haircut:10,
      works:({condo:250,house:450,demolish:250,land:0,other:0})[mode],
      buyRate:3.3, sellRate:3.3, buyFixed:6.6, sellFixed:6.6, taxRate:3,
      interest:2.5, months:6, monthlyTax:1, management:mode==='condo'?2.5:0, extra:0, checked:false};
  }
  function assumptions(p, mode) {
    return {...defaults(mode), ...(saved[p.key]?.[mode] || {})};
  }
  function calculate(p, mode, v) {
    const refs = examples(p, mode, v);
    const sold = refs.length > 0 && refs[0].sold;
    const manual = v.resale !== '' && Number(v.resale) > 0;
    let resale = 0;
    if (manual) resale = Number(v.resale);
    else if (refs.length) {
      const prices = refs.map(e => e.price / e.area).sort((a,b) => a-b);
      const mid = Math.floor(prices.length/2);
      const median = prices.length%2 ? prices[mid] : (prices[mid-1]+prices[mid])/2;
      resale = Math.floor(size(p, mode) * median * (sold ? 1 : 1-v.haircut/100));
    }
    const profitBase = resale * (1-v.sellRate/100) - v.sellFixed - v.buyFixed - v.works -
      (v.management + v.monthlyTax) * v.months - v.extra;
    const factor = 1 + v.buyRate/100 + v.taxRate/100 + v.interest/100 * v.months/12;
    const cap = Math.floor((profitBase - target) / factor + 1e-9);
    const known = resale > 0 && p.price_man > 0;
    const needed = Math.max(0, p.price_man - cap);
    const weak = !manual && refs.length && !sold && (refs.length < 2 || refs[0].rank < 2);
    const ready = known && ((mode === 'condo' && !weak) || v.checked) && (!manual || Boolean(v.reference.trim()));
    return {mode,refs,sold,manual,resale,cap,needed,pct:p.price_man>0 ? needed/p.price_man*100 : 0,
      known,ready,atAsk:profitBase-p.price_man*factor,atCap:profitBase-cap*factor};
  }
  function get(p) {
    if (!estimates.has(p)) estimates.set(p, modes(p).map(mode => calculate(p,mode,assumptions(p,mode))));
    return estimates.get(p);
  }
  function matches(p) { return matchesFilter(p,filter,maxDiscount); }
  function matchesFilter(p,filter,maxDiscount) {
    if (filter === 'all') return true;
    const results = get(p);
    if (filter === 'review') return !results.some(r => r.ready);
    return results.some(r => r.known && r.cap > 0 && (filter==='ask' ? r.needed===0 :
      r.needed>0 && r.pct<=maxDiscount));
  }
  function summary(r) {
    if (!r.known) return '要査定 · 想定再販価格を確認';
    if (r.cap <= 0) return '試算上、利益300万円に届く購入額なし';
    return '買取上限 ' + money(r.cap) + ' ／ ' + (r.needed ? '指値 ' + money(r.needed) + '引き（' +
      r.pct.toFixed(1) + '%）' : '売値で目標達成');
  }
  function card(p, compact = false) {
    const results = get(p);
    if (compact && results.every(r => !r.known)) {
      return '<button class="value-card value-pending" data-value-key="'+escapeAttr(p.key)+'"><strong>利益300万円 · 要査定</strong><span>仕入れ査定を開く ›</span></button>';
    }
    const items = results.map(r => {
      const source = !r.known ? '' : r.manual ? '入力査定' : r.sold ? '成約参考' : r.refs[0]?.rank === 1 ? '過去売出参考' : '売出参考';
      return '<div><small>'+modeNames[r.mode]+(source?' · '+source:'')+(r.known && !r.ready?' · 要確認':'')+'</small><strong>'+
        summary(r)+'</strong>'+ (r.known ? '<small>想定再販 '+money(r.resale)+' ／ 売値での税引前利益 '+money(Math.floor(r.atAsk))+'</small>' : '')+'</div>';
    }).join('');
    return '<button class="value-card" data-value-key="'+escapeAttr(p.key)+'">'+items+
      '<span>利益300万円の査定・内訳を見る ›</span></button>';
  }
  const numericFields = [
    ['works','工事・解体費（万円）'],['months','保有期間（月）'],['management','管理費・修繕積立金等（月額・万円）'],
    ['monthlyTax','固定資産税等（月額・万円）'],['interest','金利（年％・購入額全額借入想定）'],
    ['buyRate','購入仲介費率（％）'],['buyFixed','購入仲介の固定額（万円）'],
    ['sellRate','売却仲介費率（％）'],['sellFixed','売却仲介の固定額（万円）'],
    ['taxRate','登記・不動産取得税等の予算（購入額の％）'],['extra','その他費用・予備費（万円）']
  ];
  function input(key,label,value,max) {
    return '<label>'+label+'<input type="number" name="'+key+'" min="0" '+(max?'max="'+max+'" ':'')+
      'step="any" '+((key==='resale'||key.startsWith('trade'))?'':'required ')+'value="'+escapeAttr(value)+'"></label>';
  }
  function open(p,mode) {
    const drafts = editing?.p.key===p.key ? editing.drafts : {};
    editing={p,mode,drafts};
    const d=document.getElementById('valuation'),form=d.querySelector('form'),v=drafts[mode] || assumptions(p,mode);
    form.innerHTML='<div class="value-head"><h2 id="value-title">仕入れ査定</h2><button type="button" data-close>閉じる</button></div>'+
      '<p>'+escapeHtml(p.buildingName || p.address || p.key)+' ／ 売値 '+money(p.price_man)+'</p>'+
      '<label>再販方法<select name="mode">'+modes(p).map(m=>'<option value="'+m+'" '+(m===mode?'selected':'')+'>'+modeNames[m]+'</option>').join('')+'</select></label>'+
      '<output id="value-result" aria-live="polite"></output><details open><summary>再販価格と比較事例</summary><div id="value-evidence"></div>'+
      '<div class="value-grid">'+input('haircut','売出単価からの割引（％）',v.haircut,100)+input('resale','想定再販価格の上書き（万円）',v.resale)+
      '<label>上書き価格の出典<select name="source">'+['手動査定','REINS成約事例','売出事例'].map(t=>'<option '+(t===v.source?'selected':'')+'>'+t+'</option>').join('')+'</select></label>'+
      '<label>出典の日付<input type="date" name="sourceDate" value="'+escapeAttr(v.sourceDate)+'"></label></div>'+
      '<label>査定根拠<input name="reference" maxlength="250" placeholder="物件番号・成約単価・階や室内状態の補正など" value="'+escapeAttr(v.reference)+'"></label></details>'+
      (marketKey(p,mode)?'<details><summary>確認済みの成約事例を登録</summary><p>同じ棟・町名と用途の成約資料を1件登録できます。この端末の該当物件にも比較事例として使います。</p>'+
      '<div class="value-grid"><label>成約の物件番号・資料番号<input name="tradeId" maxlength="80" value="'+escapeAttr(v.tradeId)+'"></label>'+
      '<label>成約日<input name="tradeDate" type="date" value="'+escapeAttr(v.tradeDate)+'"></label>'+
      input('tradePrice','実際の成約価格（万円）',v.tradePrice)+input('tradeArea', (mode==='condo'?'専有':mode==='house'?'建物':'土地')+'面積（㎡）',v.tradeArea)+
      (mode==='house'?input('tradeLand','敷地面積（㎡）',v.tradeLand):'')+'</div>'+
      '<label>資料の出典・階・改修状況<input name="tradeNote" maxlength="180" placeholder="例：REINS成約資料・3階・改修済" value="'+escapeAttr(v.tradeNote)+'"></label></details>':'')+
      '<details><summary>仕入れ・再販費用の内訳</summary><p>初期値は概算予算です。実際の手数料・工事見積・税額に合わせて調整してください。</p><div class="value-grid">'+
      numericFields.map(([k,l])=>input(k,l,v[k],['interest','buyRate','sellRate','taxRate'].includes(k)?100:null)).join('')+'</div></details>'+
      ('<label class="verify"><input name="checked" type="checkbox" '+(v.checked?'checked':'')+'>'+ (mode==='condo'?'比較事例・室内状態・工事予算を確認済み':'比較事例・接道・再建築可否・用途・工事予算を確認済み')+'</label>')+
      '<p>利益は法人税・所得税前の概算です。消費税の納付見込など個別費用は「その他費用」に加算してください。入力はこの端末に保存します。</p>'+
      '<button class="value-save" type="submit">この査定を保存</button><p id="value-error" role="status"></p>';
    if (!d.open) d.showModal();
    refreshForm();
  }
  function values(form) {
    const v = {};
    for(const k of ['resale','haircut',...numericFields.map(f=>f[0])]) {
      const raw=form.elements[k].value;
      v[k]=k==='resale' && raw===''?'':Number(raw);
    }
    for(const k of ['reference','source','sourceDate']) v[k]=form.elements[k].value.trim();
    for(const k of ['tradeId','tradeDate','tradeNote']) v[k]=form.elements[k]?.value.trim() || '';
    for(const k of ['tradePrice','tradeArea','tradeLand']) v[k]=form.elements[k]?.value ? Number(form.elements[k].value) : '';
    v.checked=Boolean(form.elements.checked?.checked);
    return v;
  }
  function refreshForm() {
    const f=document.querySelector('#valuation form'),v=values(f),{p,mode}=editing;
    const r=calculate(p,mode,v);
    f.querySelector('output').textContent=!f.checkValidity()?'入力値を確認してください。':summary(r)+
      (r.known?'｜想定再販 '+money(r.resale)+'・売値購入時の利益 '+money(Math.floor(r.atAsk))+
        (r.cap>0?'・上限購入時の費用 '+money(r.resale-r.cap-r.atCap)+'／利益 '+money(Math.floor(r.atCap+1e-7)):''):'');
    const lines=r.refs.map(e=>'<li>'+ (e.sold?'成約日 ':e.rank===1?'過去売出・資料確認日 ':'売出・資料確認日 ')+escapeHtml(fmtDate(e.ts))+' ／ '+escapeHtml(e.key)+' ／ '+
      money(e.price)+' ／ '+e.area+'㎡'+(mode==='land'||mode==='demolish'?' ／ '+money(e.price/e.area*3.305785)+'/坪':'')+
      (e.floor?' ／ '+escapeHtml(e.floor):'')+(e.condition?' ／ '+escapeHtml(e.condition):'')+'</li>').join('');
    f.querySelector('#value-evidence').innerHTML='<p>'+(mode==='condo'?'同住所・同名マンション':'同町名・同種別')+
      'の直近2年、面積±25%を比較。成約、売出、過去の売出の順に単価中央値を使います。利益の絞り込みには「要確認」の試算も含みます。売出1件または過去の売出だけの場合は、比較事例と費用を確認してください。階・築年・改修差は個別に補正してください。</p>'+
      (lines?'<ul>'+lines+'</ul>':'<p>条件を満たす比較事例はありません。</p>');
  }
  function init() {
    document.getElementById('list').addEventListener('click', e=>{
      const btn=e.target.closest('[data-value-key]');
      if(btn){const p=allProps.find(x=>x.key===btn.dataset.valueKey);if(p)open(p,modes(p)[0]);}
    });
    const d=document.getElementById('valuation'),f=d.querySelector('form');
    f.addEventListener('click',e=>{if(e.target.closest('[data-close]'))d.close();});
    f.addEventListener('input',e=>{if(e.target.name!=='mode')refreshForm();});
    f.addEventListener('change',e=>{
      if(e.target.name==='mode'){
        const next=e.target.value;
        if(!f.reportValidity()){e.target.value=editing.mode;return;}
        if(!stage()) {e.target.value=editing.mode;return;}
        open(editing.p,next);
      }
    });
    function stage() {
      const {p,mode}=editing,v=values(f);
      if ([v.tradeId,v.tradePrice,v.tradeArea,v.tradeDate,v.tradeNote,v.tradeLand].some(Boolean) &&
          (!confirmedTrade(p,mode,v) || !v.tradeNote || v.tradeId===p.key || (mode==='house' && !(v.tradeLand>0)))) {
        f.querySelector('#value-error').textContent='比較事例の別物件番号・出典・直近2年の成約日・成約価格・面積を確認してください。';
        return false;
      }
      if(v.resale!=='' && !(v.resale>0 && v.reference && (v.source==='手動査定'||v.sourceDate))){
        f.querySelector('#value-error').textContent='上書きには正の再販価格と査定根拠、成約・売出事例には日付も入力してください。';
        return false;
      }
      editing.drafts[mode]=v;
      return true;
    }
    function persist() {
      if(!stage()) return false;
      const {p,drafts}=editing;
      try {
        const latest=JSON.parse(localStorage.getItem(storageKey)||'{}') || {};
        latest[p.key]={...latest[p.key],...drafts};
        localStorage.setItem(storageKey,JSON.stringify(latest));saved=latest;buildIndex(allProps);
      } catch(_){f.querySelector('#value-error').textContent='端末に保存できませんでした。';return false;}
      return true;
    }
    f.addEventListener('submit',e=>{e.preventDefault();if(persist())d.close();});
    d.addEventListener('close',()=>{editing=null;render();if(currentSource==="watch")Watch.render();});
    const bar=document.getElementById('profit-bar'),limit=document.getElementById('discount-limit');
    bar.addEventListener('click',e=>{
      const btn=e.target.closest('[data-profit]');if(!btn)return;
      filter=btn.dataset.profit;
      for(const b of bar.querySelectorAll('button')){b.classList.toggle('active',b===btn);b.setAttribute('aria-pressed',String(b===btn));}
      limit.hidden=filter!=='offer';render();
    });
    limit.querySelector('input').addEventListener('input',e=>{
      maxDiscount=e.target.value!=='' && e.target.validity.valid?Number(e.target.value):-1;render();
    });
  }
  return {buildIndex,matches,matchesFilter,card,init, openProperty: p => open(p,modes(p)[0])};
})();
