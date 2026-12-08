"""Подтяжка квартир с сайтов застройщиков для шаблона «Карта новостроек».

Запуск из корня репозитория: python3 novostroyki/tools/update.py
Читает novostroyki/data.json и для каждого ЖК с полем "source" пишет
novostroyki/flats/<id ЖК>.json. Если сайт застройщика не ответил — файл ЖК
не трогается, остальные ЖК обновляются.

Добавить нового застройщика: напишите функцию fetch_<тип>(source) по образцу
fetch_brusnika (возвращает список квартир в формате conv) и добавьте её в ADAPTERS.
"""
import datetime
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36'


def get(url):
    last = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode('utf-8'))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f'{url}: {last}')


# ---------- Брусника (любой город: moskva.brusnika.ru, ekaterinburg.brusnika.ru, ...) ----------
def fetch_brusnika(src):
    host = src.get('host') or 'moskva.brusnika.ru'
    api = f'https://{host}/api'
    cid = src.get('complex_id') or get(f'{api}/projects/{src["slug"]}/')['id']
    out = []
    for booked in (False, True):
        off = 0
        while True:
            d = get(f'{api}/filter/flats/?offset={off}&limit=50&ordering=price_order&is_group=0'
                    f'&is_booked={"true" if booked else "false"}&complex={cid}')
            for f in d.get('results', []):
                base = f.get('price') or 0
                site = float(f.get('price_marketing') or 0)
                if not (f.get('show_price_marketing') and site and site < base):
                    site = base
                promo = f.get('active_promo_price') if f.get('active_promo_price') and f['active_promo_price'] < site else None
                item = dict(id=f['flat_id'], b=f.get('building_name'), s=f.get('section_number'), fl=f.get('floor'),
                            ff=f.get('section_floors_count'), r=f.get('rooms') or 0, a=f.get('square'),
                            base=round(base), site=round(site), promo=round(promo) if promo else None,
                            pd=(f.get('active_promo_date') or '')[:10] if promo else None,
                            d=(f.get('delivery_title') or '').replace('Срок сдачи: ', ''),
                            tags=f.get('tags') or [], img=f.get('main_flat_image'), url=f.get('page_url'))
                if booked:
                    item['bk'] = 1
                out.append(item)
            off += 50
            if not d.get('next'):
                break
            time.sleep(0.6)
    seen, res = set(), []
    for f in out:  # квартира в продаже важнее записи о брони
        if f['id'] not in seen:
            seen.add(f['id'])
            res.append(f)
    return res


ADAPTERS = {'brusnika': fetch_brusnika}


def main():
    data = json.load(open(os.path.join(ROOT, 'data.json'), encoding='utf-8'))
    os.makedirs(os.path.join(ROOT, 'flats'), exist_ok=True)
    msk = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)
    ok = failed = 0
    for p in data.get('projects', []):
        src = p.get('source') or {}
        fn = ADAPTERS.get(src.get('type'))
        if not fn:
            continue
        try:
            flats = fn(src)
            if not flats:
                raise RuntimeError('пустой список квартир')
            json.dump({'updated': msk.strftime('%d.%m.%Y %H:%M'), 'flats': flats},
                      open(os.path.join(ROOT, 'flats', p['id'] + '.json'), 'w', encoding='utf-8'),
                      ensure_ascii=False, separators=(',', ':'))
            print(f'{p["name"]}: {sum(1 for f in flats if not f.get("bk"))} в продаже, {sum(1 for f in flats if f.get("bk"))} в брони')
            ok += 1
        except Exception as e:  # noqa: BLE001
            print(f'{p["name"]}: не обновлён — {e}')
            failed += 1
        time.sleep(0.5)
    print(f'Обновлено ЖК: {ok}, с ошибкой: {failed}')
    if failed and not ok:
        sys.exit(1)


if __name__ == '__main__':
    main()
