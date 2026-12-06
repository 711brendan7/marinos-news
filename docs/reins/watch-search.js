// Normalize the legacy Watch feed for search without changing its stored records.
const WatchListing = (() => {
  const clean = text => String(text || '').normalize('NFKC').trim();
  function priceInMan(value) {
    const text = clean(value).replace(/[\s,]/g, '');
    const match = text.match(/^(?:(\d+(?:\.\d+)?)億)?(?:(\d+(?:\.\d+)?)万)?円$/);
    if (match && (match[1] || match[2])) return Number(match[1] || 0)*10000 + Number(match[2] || 0);
    return /^\d+円$/.test(text) ? Number(text.slice(0,-1))/10000 : 0;
  }
  function propertyType(p, path) {
    const title = clean(p.ptype || p.title).replace(/\s/g,'');
    if (/賃貸|賃料/.test(title + p.price) || /\/(chintai|rent)\//.test(path)) return '賃貸';
    if (/一棟|1棟|収益アパート/.test(title)) return '一棟';
    if (/一戸建|戸建/.test(title) || /\/(kodate|ebh)\//.test(path)) return '戸建';
    if (/マンション|^区分/.test(title) || /\/(mansion|ms|ebm)\//.test(path)) return '区分';
    if (/^土地|売土地|住宅用地|売地/.test(title) || /\/(tochi|uri-tochi|land|ebl)\//.test(path)) return '土地';
    return '種別不明';
  }
  function describe(p) {
    let path = '';
    try { path = new URL(p.url).pathname.toLowerCase(); } catch (_) {}
    const ptype = propertyType(p, path);
    const title = clean(p.title);
    const address = clean(p.address).replace(/Google\s*Maps\s*$/i,'').replace(/\s/g,'');
    const prefFree = address.replace(/^(?:東京都|北海道|京都府|大阪府|.{2,3}県)/,'');
    const area = prefFree.match(/^(.+?市|.+?区|.+?郡.+?[町村])/)?.[1] || 'エリア不明';
    const subject = title.replace(/^(?:中古|新築|売)?マンション\s*/, '').trim();
    const buildingName = p.buildingName || (ptype === '区分' && subject && !address.includes(subject.replace(/\s/g,'')) && !/^(神奈川県|東京都|横須賀市|三浦市)/.test(subject) ? subject : '');
    const layout = clean(p.layout);
    const size = Number(layout.match(/([\d.]+)\s*(?:m2|m²|㎡)/i)?.[1]) || 0;
    const land = Number(layout.match(/(?:土地|敷地)(?:面積)?[\s:]*([\d.]+)\s*m2/i)?.[1]) || 0;
    const building = Number(layout.match(/(?:建物|延床)(?:面積)?[\s:]*([\d.]+)\s*m2/i)?.[1]) || 0;
    const unit = Number(layout.match(/専有(?:面積)?[\s:]*([\d.]+)\s*m2/i)?.[1]) || 0;
    const singleSize = (layout.match(/m2/gi)||[]).length === 1 ? size : 0;
    const sourceStatus = p.company === 'ドリームプランニング' ?
      (/契約済|成約済/.test(title) ? '成約' : /販売終了/.test(title) ? '掲載外' :
       /契約予定|商談中/.test(title) ? '商談中' : '') : '';
    const status = clean(p.tradeStatus || p.saleStatus || sourceStatus);
    const sale = status ? saleGroup({tradeStatus:status}) : '未確認';
    return {key:'watch:'+p.url, area, ptype, address, sale, buildingName,
      price_man:ptype === '賃貸' ? 0 : priceInMan(p.price),
      unitArea:ptype==='区分'?(unit || singleSize):0, land_m2:land || (ptype==='土地'?singleSize:0),
      building_m2:building || (ptype==='戸建' && !land ? singleSize : 0),
      terms:clean([title,p.address,buildingName,p.company,p.layout,p.price,area,ptype].join(' ')).toLowerCase().replace(/\s/g,'')};
  }
  return {describe,clean};
})();
