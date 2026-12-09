"""Обновление квартир Текты для сайта «Текта для агентов».

Запуск из корня репозитория: python3 tekta/tools/update.py
Скачивает XML-фиды Текты (tekta.ru/xml/...), берёт квартиры и офисы
в статусе «Свободен» (в продаже) и «Устная/Платная бронь» (помечаются bk:1)
докачивает планировки новых лотов в tekta/plans/ (со страниц этажей tekta.ru)
и пересобирает tekta/flats.json.
Если фид не скачался или по проекту нет ни одного лота в продаже,
файл не меняется.
"""
import datetime
import html
import io
import json
import re
import os
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
FEEDS = {
    'twelve': 'https://tekta.ru/xml/twelve/twelve.xml',
    'era': 'https://tekta.ru/xml/era/Era.xml',
    'ever': 'https://tekta.ru/xml/ever/ever.xml',
    'air': 'https://tekta.ru/xml/air/AIR2.xml',
    'pyzhevsky': 'https://tekta.ru/xml/Pyzhevsky/Pyzhevsky.xml',
}
SALE = {'Свободен'}
BOOKED = {'Устная бронь', 'Платная бронь'}
TYPES = {'Квартира', 'Офис'}
FEATURES = [  # поле фида -> метка на сайте
    ('IntMasterBedroom', 'Мастер-спальня'), ('IntTerrace', 'Терраса'), ('IntTer1', 'Терраса'),
    ('IntTerassa2', 'Терраса'), ('IntFrenchBalcony', 'Французский балкон'), ('IntLoggia', 'Лоджия'),
    ('IntCornerGlazing', 'Угловое остекление'), ('IntTopFloor', 'Верхний этаж'), ('IntPenthouse', 'Пентхаус'),
    ('IntLevel2', 'Двухуровневая'), ('IntDoubleFloor', 'Двухуровневая'), ('IntCityHouse', 'Сити-хаус'),
    ('IntSauna', 'Сауна'), ('IntBathWindow', 'Окно в ванной'), ('IntWinterGarden', 'Зимний сад'),
    ('Int2Shine', 'Двусторонняя ориентация'), ('IntSeparateInput', 'Отдельный вход'),
    ('IntParkingSpaceGift', 'Машиноместо в подарок'),
]
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'


def get(url, tries=4):
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            if getattr(e, 'code', None) == 404:
                break
            if attempt + 1 < tries:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f'Не удалось получить {url}: {last}')


SITE = 'https://tekta.ru'
FLOORS = {}
FLOORMAP = {}  # код лота -> (svg этажа, svg выделения, ref)
SELS = {}
VIEWS = {}  # код лота -> файл вида из окна


def floor_plans(slug, k, s, f):
    """Код лота -> путь к SVG-планировке со страницы этажа на tekta.ru."""
    key = (slug, k, s, f)
    if key not in FLOORS:
        res = {}
        try:
            page = get(f'{SITE}/projects/{slug}/plans/korpus{k}/section{s}/floor{f}', tries=2).decode('utf-8', 'ignore')
            for m in re.finditer(r'"(&#x5B;&#x7B;&quot;svg[^"]*)"', page):
                try:
                    data = json.loads(html.unescape(m.group(1)))
                except ValueError:
                    continue
                for blk in data:
                    for it in blk.get('items', []):
                        x = it.get('data', {})
                        if x.get('code') and x.get('img'):
                            res[x['code']] = x['img']
                            if '/floor/' in (blk.get('img') or ''):
                                FLOORMAP[x['code']] = (blk['img'], blk.get('svg'), str(x.get('ref', '')))
        except Exception as e:  # noqa: BLE001
            print('Страница этажа не открылась', key, e)
        FLOORS[key] = res
        time.sleep(0.3)
    return FLOORS[key]


def guess_plans(slug, o):
    k, s, f = o.findtext('Korpusnumber'), o.findtext('IntSection'), o.findtext('IntStorey')
    pn, nv = o.findtext('IntProjectNumber'), o.findtext('IntNumberOnVenue')
    base = f'/uploads/projects/{slug}/apartments/'
    return [base + f'b{k}-s{s}-f{f}-p{nv}.svg', base + f'b{k}-s{s}-f{f}-p{pn}.svg', base + f'{k}_{f}_{pn}.svg']


INK = b'#22303f'  # стены и подписи
ROOM = b'#ffffff'  # заливка комнат


def recolor(raw):
    """На tekta.ru планировка — белые стены на синей заливке. Делаем классический вид:
    белые комнаты, тёмные стены и подписи."""
    raw = re.sub(rb'#(?:fff|FFF|ffffff|FFFFFF)\b', b'@@INK@@', raw)
    def blue(m):  # любые оттенки фирменного синего Текты -> белые комнаты
        h = m.group(1).decode()
        if len(h) == 3:
            h = ''.join(c * 2 for c in h)
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return ROOM if (b - r > 40 and b < 230) else m.group(0)
    raw = re.sub(rb'#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b', blue, raw)
    return raw.replace(b'@@INK@@', INK)


def sized(raw):
    """У svg AIR внешний <svg> без размеров — берём их из viewBox."""
    m = re.search(rb'<svg\b[^>]*>', raw)
    if m and not re.search(rb'\swidth=', m.group(0)):
        vb = re.search(rb'viewBox="\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)', raw)
        if vb:
            raw = raw[:m.start()] + raw[m.start():].replace(b'<svg ', b'<svg width="%s" height="%s" ' % (vb.group(1), vb.group(2)), 1)
    return raw


def to_webp(raw, out):
    from PIL import Image
    import cairosvg
    raw = sized(raw)
    png = cairosvg.svg2png(bytestring=recolor(raw), output_width=1800)
    im = Image.open(io.BytesIO(png)).convert('RGBA')
    bg = Image.new('RGBA', im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    im = bg.convert('RGB')
    box = im.point(lambda v: 255 if v > 245 else 0).convert('L').point(lambda v: 255 - v).getbbox()
    if box:
        im = im.crop(box)
    im.thumbnail((1520, 1140))
    canvas = Image.new('RGB', (1600, 1200), (255, 255, 255))
    canvas.paste(im, ((1600 - im.width) // 2, (1200 - im.height) // 2))
    canvas.save(out, 'WEBP', quality=82)


def floor_img(img, floors_dir):
    """Поэтажный план -> floors/<имя>.webp (без обрезки, чтобы совпадало выделение)."""
    from PIL import Image
    import cairosvg
    name = os.path.basename(img).replace('.svg', '') 
    name = img.split('/projects/')[1].split('/')[0] + '-' + name + '.webp'
    path = os.path.join(floors_dir, name)
    if not os.path.exists(path):
        raw = get(SITE + img, tries=2)
        png = cairosvg.svg2png(bytestring=recolor(sized(raw)), output_width=1000)
        im = Image.open(io.BytesIO(png)).convert('RGBA')
        bg = Image.new('RGBA', im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        bg.convert('RGB').save(path, 'WEBP', quality=72)
        time.sleep(0.2)
    return name


def floor_shape(sel, ref):
    """Контур лота из svg выделения: (viewBox, разметка фигуры)."""
    if sel not in SELS:
        try:
            SELS[sel] = get(SITE + sel, tries=2).decode('utf-8', 'ignore')
        except Exception:  # noqa: BLE001
            SELS[sel] = ''
    t = SELS[sel]
    vb = re.search(r'viewBox="([^"]+)"', t)
    m = re.search(r'<(polygon|rect|path|polyline)\b[^>]*\bid="_%s"[^>]*>' % re.escape(ref), t) or \
        re.search(r'<(polygon|rect|path|polyline)\b[^>]*data-hoverable="%s"[^>]*>' % re.escape(ref), t)
    if not (vb and m):
        return None, None
    tag = m.group(1)
    attrs = ''.join(f' {a}="{v}"' for a, v in re.findall(r'\b(points|d|x|y|width|height|transform)="([^"]*)"', m.group(0)))
    return vb.group(1), f'<{tag}{attrs}/>'


def twelve_view(code, views_dir):
    """Вид из окна TWELVE: панорама со страницы квартиры на twelve.ru."""
    try:
        page = get(f'https://twelve.ru/flats/{code}', tries=2).decode('utf-8', 'ignore')
    except Exception:  # noqa: BLE001
        return None
    m = re.search(r'data-panorama-image="([^"]+)"', page)
    if not m:
        return None
    src = m.group(1)
    name = 'twelve-' + os.path.basename(src).rsplit('.', 1)[0] + '.webp'
    path = os.path.join(views_dir, name)
    if not os.path.exists(path):
        from PIL import Image
        raw = get('https://twelve.ru' + src, tries=2)
        im = Image.open(io.BytesIO(raw)).convert('RGB')
        im.thumbnail((2400, 1200))
        im.save(path, 'WEBP', quality=72)
    return name


def fetch_plan(slug, o, code, plans_dir):
    """Сохраняет планировку лота в plans/<код>.webp. Возвращает имя файла или None."""
    name = code + '.webp'
    path = os.path.join(plans_dir, name)
    if os.path.exists(path):
        return name
    k, s, f = o.findtext('Korpusnumber'), o.findtext('IntSection'), o.findtext('IntStorey')
    known = floor_plans(slug, k, s, f).get(code)
    for src in ([known] if known else []) + guess_plans(slug, o):
        try:
            raw = get(SITE + src, tries=1)
            if b'<svg' not in raw[:3000]:
                continue
            to_webp(raw, path)
            time.sleep(0.2)
            return name
        except Exception:  # noqa: BLE001
            continue
    return None


def num(x, default=0.0):
    try:
        return float((x or '').replace(',', '.').replace(' ', ''))
    except ValueError:
        return default


def delivery(iso, today):
    if not iso:
        return 'Сдан'
    if iso[:10] <= today:
        return 'Сдан'
    y, m = int(iso[:4]), int(iso[5:7])
    return f'{(m - 1) // 3 + 1} квартал {y}'


def ceil_txt(x):
    x = (x or '').strip()
    if not x:
        return None
    parts = []
    for p in x.split('/'):
        v = num(p)
        parts.append(f'{v:.2f}'.rstrip('0').rstrip('.').replace('.', ',') if v else p.strip())
    return '/'.join(parts)


def conv(o, slug, kmeta, today, plans_dir):
    typ = o.findtext('ObjectType')
    base = round(num(o.findtext('IntCost')))
    site = round(num(o.findtext('IntDiscountedCostForSite')))
    if not site or site >= base:
        site = base
    k = o.findtext('Korpus') or ''
    kn = o.findtext('Korpusnumber') or k
    rm = (o.findtext('Roominess') or '').strip()
    rooms = int(num(o.findtext('IntRoomCount'))) if o.findtext('IntRoomCount') else None
    if rm == 'С':
        rooms = 0
    tags = []
    for f, label in FEATURES:
        if (o.findtext(f) or '0').strip() not in ('0', '') and label not in tags:
            tags.append(label)
    fin = (o.findtext('IntDecorationType') or '').strip()
    fin = {'WB': 'White box'}.get(fin, fin)
    d = dict(
        id=o.findtext('ObjectIntName') or o.findtext('officeIntName'), slug=slug,
        t='o' if typ == 'Офис' else 'f', b=f'Корпус {kn}', s=o.findtext('IntSection') or '',
        fl=int(num(o.findtext('IntStorey'))), ff=kmeta['floors'].get(k) or None,
        n=o.findtext('IntProjectNumber') or '', r=rooms, rl=rm or None,
        ot=(o.findtext('IntOfficeType') or '').strip() or None,
        a=num(o.findtext('IntProjectedArea')), base=base, site=site,
        dp=round(num(o.findtext('IntDiscountSitePercentage'))) if site < base else 0,
        d=delivery(kmeta['date'].get(k), today), fin=fin or None,
        ceil=ceil_txt(o.findtext('IntCeilingHeight')),
        view=(o.findtext('IntViewCharacteristic') or '').strip() or None, tags=tags,
    )
    d['img'] = fetch_plan(slug, o, d['id'], plans_dir)
    try:
        floor_plans(slug, o.findtext('Korpusnumber'), o.findtext('IntSection'), o.findtext('IntStorey'))
        fm = FLOORMAP.get(d['id'])
        if fm:
            vb, shape = floor_shape(fm[1], fm[2]) if fm[1] else (None, None)
            d['fp'] = floor_img(fm[0], os.path.join(ROOT, 'floors'))
            if shape:
                d['fvb'], d['fs'] = vb, shape
    except Exception as e:  # noqa: BLE001
        print('Поэтажка не получилась', d['id'], e)
    if slug == 'twelve':
        v = twelve_view(d['id'], os.path.join(ROOT, 'views'))
        if v:
            d['wv'] = v
    if o.findtext('Status') in BOOKED:
        d['bk'] = 1
    return d


def main():
    msk = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)
    today = msk.strftime('%Y-%m-%d')
    flats_path = os.path.join(ROOT, 'flats.json')
    plans_dir = os.path.join(ROOT, 'plans')
    os.makedirs(plans_dir, exist_ok=True)
    os.makedirs(os.path.join(ROOT, 'floors'), exist_ok=True)
    os.makedirs(os.path.join(ROOT, 'views'), exist_ok=True)
    old_ids = set()
    if os.path.exists(flats_path):
        old_ids = {f['id'] for f in json.load(open(flats_path, encoding='utf-8'))['flats']}
    flats, report, projects = [], [], {}
    for slug, url in FEEDS.items():
        root = ET.fromstring(get(url))
        proj = root.find('project')
        kmeta = {'date': {}, 'floors': {}}
        for k in root.iter('korpus'):
            kmeta['date'][k.findtext('IntTradeName')] = (k.findtext('IntCheckInDate') or '').strip()
        objs = [el for el in root.iter() if el.find('ObjectType') is not None]
        for o in objs:
            k = o.findtext('Korpus')
            kmeta['floors'][k] = max(kmeta['floors'].get(k, 0), int(num(o.findtext('IntStorey'))))
        items = [conv(o, slug, kmeta, today, plans_dir) for o in objs
                 if o.findtext('ObjectType') in TYPES and o.findtext('Status') in SALE | BOOKED]
        if not any(not x.get('bk') for x in items):
            print(f'Нет лотов в продаже по проекту {slug} — обновление остановлено')
            sys.exit(1)
        projects[slug] = {'sync': (proj.findtext('SyncDate') or '').strip(),
                          'email': (proj.findtext('IntEmailOfSalesDepartment') or '').strip(),
                          'site': (proj.findtext('IntProjectSite') or '').strip()}
        flats += items
        ids = {x['id'] for x in items}
        report.append(f'{slug}: в продаже {sum(1 for x in items if not x.get("bk"))}, '
                      f'в брони {sum(1 for x in items if x.get("bk"))}, новых {len(ids - old_ids)}, '
                      f'без планировки {sum(1 for x in items if not x["img"])}')
    json.dump({'date': msk.strftime('%d.%m.%Y'), 'updated': msk.strftime('%d.%m.%Y %H:%M'),
               'projects': projects, 'flats': flats},
              open(flats_path, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    print('\n'.join(report))
    print('Всего лотов:', len(flats))


if __name__ == '__main__':
    main()
