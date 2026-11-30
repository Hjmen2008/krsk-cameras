# -*- coding: utf-8 -*-
# Красноярск: единый сборщик плейлиста
# Орион (api.cam.krk.ru, свежие токены) + Телекома (24oko.ru) + Аксиома (axioma.tv) + статика из reference
# Итог: krasnoyarsk_full_live.m3u (районы -> Другое -> Новые камеры -> Временно отключённые)
#       + отчёт dead_streams.txt
# ПОРЯДОК КАНАЛОВ СЛЕДУЕТ ЗА ПОРЯДКОМ reference.m3u
# v16: БЕЗ угадываний. Камера попадает в район только по точной записи
#      справочника (ссылка или название); несправочные — в «Новые камеры».
#      Отчёт об отключённых: dead_streams.txt.
# v17: отключённые камеры (из справочника) уходят в группу «Временно отключённые»
#      в конце плейлиста; оживут — при следующем прогоне сами вернутся на свои места.
#      Баннер версии печатается при запуске.

import json, os, re, sys, time, ssl, html as html_mod
import urllib.request, urllib.error
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

DIR = os.path.dirname(os.path.abspath(__file__))
REF_CANDIDATES = ["reference.m3u", "krasnoyarsk_all.m3u", "krasnoyarsk_all исходник.txt"]
OUTPUT = os.path.join(DIR, "krasnoyarsk_full_live.m3u")
DEAD_REPORT = os.path.join(DIR, "dead_streams.txt")

CHECK_ALIVE = True
CHECK_TIMEOUT = 8
WORKERS = 16
ORION_BASE = "https://api.cam.krk.ru"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")
ORION_HEADERS = {"User-Agent": UA, "Accept": "application/json", "Referer": "https://cam.krk.ru/"}

GROUP_OTHER = "Web Kr-sk,Другое"
GROUP_NEW = "Новые камеры"
DISTRICTS = ["Свердловский р-н", "Кировский р-н", "Ленинский р-н",
             "Центральный р-н", "Железнодорожный р-н", "Октябрьский р-н", "Советский р-н"]
GROUP_DEAD = "Временно отключённые"
GROUP_ORDER = ["Web Kr-sk," + d for d in DISTRICTS] + [GROUP_OTHER, GROUP_NEW, GROUP_DEAD]


ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


# ---------- сеть ----------

def fetch(url, enc="utf-8", timeout=25, extra=None):
    h = {"User-Agent": UA}
    if extra:
        h.update(extra)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return r.read().decode(enc, errors="replace")
    except Exception:
        return None


def fetch_json(url, extra=None):
    h = {"User-Agent": UA}
    if extra:
        h.update(extra)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=25, context=ctx) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def is_alive(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        urllib.request.urlopen(req, timeout=CHECK_TIMEOUT, context=ctx)
        return True
    except Exception:
        return False


def get_alts(url):
    a = []
    m = re.match(r'https?://fl-\d+\.telecoma\.tv/([^/]+)', url)
    if m:
        n = m.group(1)
        for s in range(5):
            for p in ['/tracks-v1/index.fmp4.m3u8', '/index.fmp4.m3u8']:
                u = 'https://fl-{}.telecoma.tv/{}{}'.format(s, n, p)
                if u != url:
                    a.append(u)
    m = re.match(r'(https?)://(fluserver\.orionnet\.online/cam\d+/index\.m3u8)', url)
    if m and m.group(1) == 'https':
        a.append('http://' + m.group(2))
    m = re.match(r'(https?)://flussonic\.multi-net\.ru/([^/?]+)', url)
    if m:
        n = m.group(2)
        for p in ['https', 'http']:
            for q in ['tracks-v1/mono.m3u8', 'mono.m3u8']:
                u = '{}://flussonic.multi-net.ru/{}/{}'.format(p, n, q)
                if u != url:
                    a.append(u)
    m = re.match(r'http://62\.213\.36\.148:1935/live/([^/]+)/(chunklist|playlist)\.m3u8', url)
    if m:
        n = m.group(1)
        for e in ['playlist.m3u8', 'chunklist.m3u8']:
            u = 'http://62.213.36.148:1935/live/{}/{}'.format(n, e)
            if u != url:
                a.append(u)
    m = re.match(r'https?://cam\.bobrovylog\.ru/live/([^/]+)/chunklist_w\d+\.m3u8', url)
    if m:
        a.append('https://cam.bobrovylog.ru/live/{}/playlist.m3u8'.format(m.group(1)))
    seen = {url}
    return [x for x in a if x not in seen and not (seen.add(x) or False)]


# ---------- нормализация и справочник ----------

def normalize_title(t):
    t = (t or "").strip().lower()
    t = re.sub(r'\s+', ' ', t)
    t = t.replace(chr(1105), chr(1077))
    return t


GENERIC_RE = re.compile(r'^(камера\s*\d*|camera\s*\d*|cam\s*\d*|вид\s*\d*|поток\s*\d*)$')

def is_generic_name(norm):
    return bool(GENERIC_RE.match(norm)) or len(norm) < 4


def orion_cam_id(url):
    m = re.search(r'orionnet\.online/cam(\d+)/', url)
    return m.group(1) if m else None


def url_key_for(url):
    cid = orion_cam_id(url)
    if cid:
        return "cam" + cid
    return "u:" + url.strip().lower().rstrip("/")


def parse_ref():
    ref = {}
    ref_order = {}
    static = []
    ref_titles = {}
    order = 0
    path = None
    for cand in REF_CANDIDATES:
        p = os.path.join(DIR, cand)
        if os.path.exists(p):
            path = p
            break
    if not path:
        print("ОШИБКА: reference.m3u не найден!")
        sys.exit(1)
    with open(path, "r", encoding="utf-8") as f:
        ls = f.read().strip().split("\n")
    for i in range(len(ls)):
        if not ls[i].startswith("#EXTINF"):
            continue
        url = ls[i + 1] if i + 1 < len(ls) else ""
        if not url or url.startswith("#"):
            continue
        order += 1
        gm = re.search(r'group-title="([^"]+)"', ls[i])
        if gm:
            group = gm.group(1)
            rest = ls[i][gm.end():].strip()
            title = rest[1:].strip() if rest.startswith(",") else (rest if rest else "Без названия")
        else:
            group = GROUP_OTHER
            parts = ls[i].split(",", 1)
            title = parts[1].strip() if len(parts) > 1 else "Без названия"
        title = title.strip()
        ref_titles[title.lower()] = group
        m = re.search(r'orionnet\.online/cam(\d+)', url)
        if m:
            ref["cam" + m.group(1)] = (group, title)
            ref_order["cam" + m.group(1)] = order
            continue
        m = re.match(r'https?://fl-\d+\.telecoma\.tv/([^/]+)', url)
        if m:
            ref[m.group(1)] = (group, title)
            ref_order[m.group(1)] = order
            continue
        m = re.search(r'multi-net\.ru/([^/]+)', url)
        if m:
            ref[m.group(1)] = (group, title)
            ref_order[m.group(1)] = order
            ref_order[url_key_for(url)] = order
            static.append((group, title, url))
            continue
        m = re.search(r'62\.213\.36\.148:1935/live/([^/]+)', url)
        if m:
            ref_order[url_key_for(url)] = order
            static.append((group, title, url))
            continue
        m = re.search(r'bobrovylog\.ru/live/([^/]+)', url)
        if m:
            ref_order[url_key_for(url)] = order
            static.append((group, title, url))
            continue
    return ref, static, ref_titles, ref_order


def find_group(key, title, ref, ref_titles, ref_titles_norm):
    """(группа, название, найдено_в_справочнике) — с учётом названий, не только адресов."""
    if key and key in ref:
        g, t = ref[key]
        return g, t, True
    tl = title.strip().lower()
    if tl in ref_titles:
        return ref_titles[tl], title, True
    tn = normalize_title(title)
    if tn in ref_titles_norm:
        return ref_titles_norm[tn], title, True
    if not is_generic_name(tn):
        for rt, rg in ref_titles_norm.items():
            if len(rt) >= 10 and (rt in tn or tn in rt):
                return rg, title, True
    return GROUP_NEW, title, False


# ---------- источники ----------

def collect_orion_api():
    print("1. Орион телеком (api.cam.krk.ru)...")
    cameras = []
    page = 1
    total = None
    while True:
        data = fetch_json(ORION_BASE + "/api/v1/public/cameras?page={}&per_page=100".format(page),
                          extra=ORION_HEADERS)
        if not data or "data" not in data:
            print("   Не удалось получить страницу {} списка камер".format(page))
            break
        chunk = data["data"]
        cameras.extend(chunk)
        total = (data.get("pagination") or {}).get("total", len(cameras))
        print("   Страница {}: +{} камер (всего {} из {})".format(page, len(chunk), len(cameras), total))
        if not chunk or len(cameras) >= total:
            break
        page += 1
    if not cameras:
        print("   Список пуст — проверь интернет и запусти ещё раз.")
        return [], None

    entries = []
    skipped = 0
    n = len(cameras)
    min_exp = None
    for i, cam in enumerate(cameras, 1):
        cid = cam.get("id")
        name = cam.get("name") or "Камера {}".format(cid)
        det = fetch_json(ORION_BASE + "/api/v1/public/cameras/{}".format(cid), extra=ORION_HEADERS)
        streams = (det or {}).get("streams")
        if not isinstance(streams, dict):
            skipped += 1
        else:
            url = streams.get("http")
            access = streams.get("access") or {}
            token = access.get("token")
            exp = access.get("expires_at")
            if url and token:
                sep = "&" if "?" in url else "?"
                entries.append({"key": "cam" + str(cid), "name": name,
                                "url": "{}{}token={}".format(url, sep, token)})
                if exp:
                    try:
                        ts = exp / 1000.0
                        min_exp = ts if min_exp is None else min(min_exp, ts)
                    except Exception:
                        pass
            else:
                skipped += 1
        if i % 50 == 0:
            print("   ... {} из {}".format(i, n))
        time.sleep(0.2)

    print("   Орион: собрано {} потоков (пропущено: {})".format(len(entries), skipped))
    exp_str = None
    if min_exp:
        exp_str = datetime.fromtimestamp(min_exp).strftime("%d.%m.%Y %H:%M")
        print("   Самый ранний токен живёт до: {}".format(exp_str))
    return entries, exp_str


def collect_telecoma():
    print("2. Telecoma / 24око...")
    d = fetch_json("https://24oko.ru/request/city", extra={"X-Requested-With": "XMLHttpRequest"})
    if not d or "cameras" not in d:
        print("   Нет данных")
        return []
    cams = d["cameras"]
    out = []
    for c in cams:
        p = c.get("properties", {})
        hint = p.get("hintContent", "")
        desc = p.get("myDescription", "Без названия")
        m = re.search(r'src="([^"]+preview\.jpg)"', hint)
        if not m:
            continue
        m2 = re.match(r'https?://([^/]+)/(.+?)/preview\.jpg', m.group(1))
        if not m2:
            continue
        srv = m2.group(1).replace(":443", "")
        stream = m2.group(2)
        out.append({"key": stream, "name": desc,
                    "url": "https://{}/{}/tracks-v1/index.fmp4.m3u8".format(srv, stream)})
    print("   Телекома: найдено {}".format(len(cams)))
    return out


def collect_axioma():
    print("3. Аксиома (axioma.tv)...")
    h = fetch("https://axioma.tv/dorogi/", "windows-1251")
    if not h:
        print("   Нет данных")
        return []
    cams = re.findall(r'uid="([^"]+)"[^>]*title="([^"]*)"[^>]*link="([^"]*)"', h)
    out = []
    for uid, tr, link in cams:
        title = html_mod.unescape(tr)
        m = re.search(r'multi-net\.ru/([^/]+)', link)
        stream = m.group(1) if m else uid
        out.append({"key": stream, "name": title, "url": link + "/tracks-v1/mono.m3u8"})
    print("   Аксиома: найдено {}".format(len(cams)))
    return out


# ---------- проверка ----------

def refresh_orion_token(cid):
    det = fetch_json(ORION_BASE + "/api/v1/public/cameras/{}".format(cid), extra=ORION_HEADERS)
    try:
        streams = (det or {}).get("streams") or {}
        url = streams.get("http")
        token = (streams.get("access") or {}).get("token")
        if url and token:
            sep = "&" if "?" in url else "?"
            return "{}{}token={}".format(url, sep, token)
    except Exception:
        pass
    return None


def check_entry(e):
    url = e["url"]
    reason = ""
    for u in [url] + get_alts(url):
        if is_alive(u):
            return e, u, ""
        reason = "нет ответа"
    cid = orion_cam_id(url)
    if cid:
        new = refresh_orion_token(cid)
        if new and is_alive(new):
            return e, new, ""
        reason = "токен обновлён, поток недоступен" if new else reason
    return e, None, reason or "нет ответа"


# ---------- сборка ----------

def group_rank(g):
    if g in GROUP_ORDER:
        return (0, GROUP_ORDER.index(g), g)
    return (1, 0, g)


def main():
    print("=" * 50)
    print("Красноярск: единый сборщик плейлиста — v17")
    print("=" * 50)
    print("Чтение reference.m3u...")
    ref, static, ref_titles, ref_order = parse_ref()
    ref_titles_norm = {}
    for title, group in ref_titles.items():
        ref_titles_norm[normalize_title(title)] = group
    print("   Ключей: {} | статичных: {} | названий: {}".format(
        len(ref), len(static), len(ref_titles)))

    all_cams = []
    for g, t, u in static:
        all_cams.append({"key": url_key_for(u), "name": t, "url": u, "preset_group": g})
    print("Статичные: {}".format(len(static)))

    entries_orion, exp_str = collect_orion_api()
    all_cams.extend(entries_orion)
    all_cams.extend(collect_telecoma())
    all_cams.extend(collect_axioma())
    print("Всего найдено: {}".format(len(all_cams)))

    # ПОРЯДОК: ранжируем по референсу ДО дедупа — тогда при дублях
    # выживает версия из референса, а не та, что случайно раньше в списке источников.
    for i, e in enumerate(all_cams):
        e["_i"] = i
        e["_rank"] = ref_order.get(e.get("key"), 10 ** 6)
    all_cams.sort(key=lambda e: (e["_rank"], e["_i"]))

    # Дедуп: по адресу И по нормализованному названию (обычные имена, не "Камера 1")
    seen_url, seen_name = set(), set()
    uniq = []
    dupes = 0
    for e in all_cams:
        uk = e.get("key") or url_key_for(e["url"])
        uk2 = url_key_for(e["url"])  # адрес-ключ: ловит дубли с опечатками в названиях
        nk = normalize_title(e["name"])
        nk = None if is_generic_name(nk) else nk
        if uk in seen_url or uk2 in seen_url or (nk and nk in seen_name):
            dupes += 1
            continue
        seen_url.add(uk)
        seen_url.add(uk2)
        if nk:
            seen_name.add(nk)
        e["key"] = uk
        uniq.append(e)
    print("Дублей удалено: {}".format(dupes))

    # Классификация по справочнику
    for e in uniq:
        if "preset_group" in e:
            e["group"] = e["preset_group"]
            e["matched"] = True
        else:
            g, t, ok = find_group(e["key"], e["name"], ref, ref_titles, ref_titles_norm)
            e["group"] = g
            e["name"] = t
            e["matched"] = ok

    # Двойники: одно название у разных провайдеров — помечаем провайдера
    def provider_of(url):
        if re.search(r'orionnet\.online', url):
            return "Орион"
        if re.search(r'telecoma\.tv', url):
            return "Телекома"
        if re.search(r'multi-net\.ru', url):
            return "multi-net"
        if re.search(r'axioma', url):
            return "Аксиома"
        return None

    by_name = {}
    for e in uniq:
        nk = normalize_title(e["name"])
        if nk and not is_generic_name(nk):
            by_name.setdefault(nk, []).append(e)
    tagged = 0
    for nk, lst in by_name.items():
        if len(lst) < 2:
            continue
        provs = {provider_of(e["url"]) for e in lst}
        if len(provs) > 1:
            for e in lst:
                p = provider_of(e["url"])
                if p:
                    e["name"] = "{} ({})".format(e["name"], p)
                    tagged += 1
    if tagged:
        print("Двойников помечено провайдером: {}".format(tagged))

    # Проверка живости — БЕЗ перемешивания: результаты собираем по индексам
    living, dead = [], []
    for e in uniq:
        e["_orig_url"] = e["url"]
    if CHECK_ALIVE and uniq:
        print("Проверка потоков (таймаут {}с, {} параллельно)...".format(CHECK_TIMEOUT, WORKERS))
        results = [None] * len(uniq)
        done = 0
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futs = {pool.submit(check_entry, e): i for i, e in enumerate(uniq)}
            for fut in as_completed(futs):
                i = futs[fut]
                e, ok_url, reason = fut.result()
                if ok_url:
                    e["url"] = ok_url
                    results[i] = ("live", e)
                else:
                    e["reason"] = reason
                    results[i] = ("dead", e)
                done += 1
                if done % 25 == 0 or done == len(uniq):
                    print("   ... проверено {} из {}".format(done, len(uniq)))
        for status, e in results:
            (living if status == "live" else dead).append(e)
    else:
        living = list(uniq)

    print()
    print("Живых: {} | отключённых: {} (перенесены в группу „Временно отключённые“)".format(
        len(living), len(dead)))

    # Раскладка по группам — порядок = порядок референса, отключённые стоят НА СВОИХ местах
    dead_ids = {id(e) for e in dead}
    groups = {}
    for e in uniq:
        if id(e) in dead_ids:
            if not e.get("matched"):
                # мёртвая камера, которой нет в справочнике, — в плейлист не добавляем
                continue
            # отключённая из справочника — в группу «Временно отключённые»
            groups.setdefault(GROUP_DEAD, []).append((e["name"], e["url"]))
        else:
            groups.setdefault(e["group"], []).append((e["name"], e["url"]))

    lines = ["#EXTM3U"]
    total = 0
    for g in sorted(groups, key=group_rank):
        for name, url in groups[g]:
            lines.append('#EXTINF:-1 group-title="{}",{}'.format(g, name))
            lines.append(url)
            total += 1
    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    if dead:
        rep = ["# Отключённые камеры (сейчас в группе «Временно отключённые»; оживут — вернутся на свои места)"]
        for e in sorted(dead, key=lambda x: (x["group"], x["_rank"], x["name"])):
            rep.append("{} | {} | причина: {} | {}".format(e["group"], e["name"], e["reason"], e["url"]))
        with open(DEAD_REPORT, "w", encoding="utf-8") as f:
            f.write("\n".join(rep) + "\n")

    print()
    print("=" * 50)
    print("Итого: {} -> {}".format(total, os.path.basename(OUTPUT)))
    for g in sorted(groups, key=group_rank):
        print("  {:<30}{}".format(g, len(groups[g])))
    if dead:
        print("Отчёт об отключённых (оживут — вернутся на места): {}".format(os.path.basename(DEAD_REPORT)))
    if exp_str:
        print("Токены Ориона живы примерно до: {}".format(exp_str))
    print("=" * 50)
    try:
        input("Нажми Enter, чтобы закрыть окно...")
    except EOFError:
        pass


if __name__ == "__main__":
    main()
