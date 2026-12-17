import base64
import json
import os
import re
import subprocess
import time
import requests
import yt_dlp
from curl_cffi import requests as cffi_requests

HISTORY_FILE = "posted_ids.json"
MAX_DURATION = 600        # Максимум 10 минут (600 секунд)
TARGET_SIZE_MB = 23.0     # Целевой размер сжатия под лимит 25 МБ
TOP_COUNT = 12            # Топ-12 видео за один раз
MAX_AGE_HOURS = 168       # За последние 7 дней (168 часов)
WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL")

# Черный список запрещенных слов и тегов (в нижнем регистре)
BANNED_KEYWORDS = [
    "nsfw", "эротика", "18+", "pron", "порно", "секс", "сиськи", "попа", "жопа", "ню", "nude",
    "хентай", "hentai", "ecchi", "этти", "rule 34", "rule34", "r34", "ахегао", "ahegao",
    "лоли", "loli", "лоликон", "lolicon", "футанари", "futanari", "яой", "yaoi", "юри", "yuri",
    "furry", "фурри", "bdsm", "бдсм", "fetish", "фетиш", "boobs", "ass", "pussy", "dick", "penis",
    "политота", "политика", "politics", "война", "war", "сво", "украина", "ukraine",
    "россия", "путин", "зеленский", "навальный", "выборы", "митинг", "протест",
    "муслим", "мусульманин", "мусульмане", "ислам", "muslim", "islam", "аллах", "коран",
    "религия", "церковь", "христианство", "иудаизм", "мечеть", "джихад", "теракт",
    "жесть", "расчлененка", "gore", "кровь", "смерть", "труп", "убийство", "авария", "дтп",
    "насилие", "драка", "избиение", "суицид", "самоубийство", "травма", "перелом",
    "роскомнадзор", "наркотики", "мефедрон", "закладки", "экстремизм", "терроризм",
    "свастика", "нацизм", "лгбт", "мерзость", "фу бля", "глисты", "паразиты", "гной", "рвота", "фекалии", "говно"
]

# Теги, в которых чаще всего публикуются видео со звуком / WebM / MP4
VIDEO_SEARCH_TAGS = [
    "видео со звуком",
    "видео",
    "webm",
    "mp4",
    "coub",
    "юмор",
    "приколы",
    "игры",
    "музыка",
    "анимация",
    "geek",
    "кино",
    "котэ"
]


def get_base_url():
    return "https:" + "/" + "/" + "joyreactor.cc"


def get_api_url():
    return "https:" + "/" + "/" + "api.joyreactor.cc/graphql"


def decode_relay_id(relay_id):
    s = str(relay_id or "").strip()
    if s.isdigit():
        return s
    try:
        padded = s + "=" * ((4 - len(s) % 4) % 4)
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
        if ":" in decoded:
            return decoded.split(":")[-1].strip()
    except Exception:
        pass
    return s


def build_session():
    session = cffi_requests.Session(impersonate="chrome")
    session.headers.update({
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Origin": get_base_url(),
        "Referer": get_base_url() + "/best",
    })
    return session


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def is_clean_post(tags, text):
    lower_tags = [t.lower() for t in tags]
    full_text_lower = (" ".join(tags) + " " + text).lower()

    for bad in BANNED_KEYWORDS:
        escaped = re.escape(bad)
        in_tags = any(tag == bad or bad in re.split(r"[\s,.-]+", tag) for tag in lower_tags)
        word_regex = re.compile(rf"(^|[^а-яёa-z0-9]){escaped}([^а-яёa-z0-9]|$)", re.IGNORECASE)
        if in_tags or word_regex.search(full_text_lower):
            return False
    return True


def clean_post_text(raw_text):
    text = str(raw_text or "")
    text = re.sub(r"&attribute_insert_\d+&", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_direct_video_url(attributes, raw_text):
    # 1. Ищем прямые видео/анимации среди атрибутов поста (PostAttributePicture / PostAttributeEmbed)
    for attr in (attributes or []):
        if not attr:
            continue
        typename = attr.get("__typename", "")

        if typename == "PostAttributePicture":
            img = attr.get("image") or {}
            raw_img_id = img.get("id")
            img_type = str(img.get("type", "")).upper()
            has_video = bool(img.get("hasVideo"))

            if raw_img_id and (has_video or img_type in ("MP4", "WEBM", "GIF")):
                num_id = decode_relay_id(raw_img_id)
                if num_id.isdigit():
                    return f"https://img10.joyreactor.cc/pics/post/mp4/{num_id}.mp4"

        elif typename == "PostAttributeEmbed":
            val = str(attr.get("value") or "").strip()
            if any(ext in val.lower() for ext in (".mp4", ".webm")):
                if val.startswith("//"):
                    return "https:" + val
                if val.startswith("http"):
                    return val

    # 2. Резервный поиск прямых ссылок на .mp4 / .webm в тексте поста
    m = re.search(r"(https?:)?//[^\s"'<>]+\.(?:mp4|webm)", str(raw_text or ""), re.IGNORECASE)
    if m:
        url = m.group(0)
        return "https:" + url if url.startswith("//") else url

    return None


def fetch_best_videos_graphql(session, history):
    seen_ids = set(str(x) for x in history)
    base_url = get_base_url()
    api_url = get_api_url()

    post_fields = """
      id
      header
      text
      rating
      createdAt
      nsfw
      unsafe
      banned
      postTags {
        tag {
          name
        }
      }
      attributes {
        __typename
        ... on PostAttributePicture {
          image {
            id
            type
            hasVideo
          }
        }
        ... on PostAttributeEmbed {
          type
          value
        }
      }
    """

    tag_blocks = []
    for idx, tag_name in enumerate(VIDEO_SEARCH_TAGS):
        tag_blocks.append(f"""
        t{idx}: tag(name: "{tag_name}") {{
          bestPager: postPager(type: BEST) {{ posts {{ {post_fields} }} }}
          goodPager: postPager(type: GOOD) {{ posts {{ {post_fields} }} }}
        }}
        """)

    query = f"""
    query {{
      mainTag: tag(name: null) {{
        bestPager: postPager(type: BEST) {{ posts {{ {post_fields} }} }}
        goodPager: postPager(type: GOOD) {{ posts {{ {post_fields} }} }}
      }}
      {"".join(tag_blocks)}
    }}
    """

    resp = session.post(api_url, json={"query": query}, timeout=45)
    if resp.status_code != 200:
        print(f"Ошибка GraphQL API: HTTP {resp.status_code} {resp.text[:300]}")
        return []

    data = resp.json()
    if "errors" in data:
        print(f"Ошибки в ответе GraphQL: {data['errors']}")

    unique_posts = {}
    root_data = data.get("data") or {}
    for tag_obj in root_data.values():
        if not tag_obj:
            continue
        for pager_key in ("bestPager", "goodPager"):
            pager = tag_obj.get(pager_key) or {}
            for p in (pager.get("posts") or []):
                if p and p.get("id"):
                    pid = decode_relay_id(p["id"])
                    if pid not in unique_posts:
                        unique_posts[pid] = p

    print(f"Всего уникальных постов получено из GraphQL: {len(unique_posts)}")

    candidates = []
    now_ts = time.time()

    for post_id, post in unique_posts.items():
        if post_id in seen_ids:
            continue

        if post.get("nsfw") or post.get("unsafe") or post.get("banned"):
            continue

        # Проверяем возраст поста (за последние 7 дней)
        created_at = post.get("createdAt")
        if created_at:
            try:
                from datetime import datetime
                dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                age_hours = (now_ts - dt.timestamp()) / 3600.0
                if age_hours > MAX_AGE_HOURS:
                    continue
            except Exception:
                pass

        video_url = extract_direct_video_url(post.get("attributes"), post.get("text"))
        if not video_url:
            continue

        raw_tags = [
            pt["tag"]["name"].strip()
            for pt in (post.get("postTags") or [])
            if pt and pt.get("tag") and pt["tag"].get("name")
        ]
        clean_text = clean_post_text(post.get("text"))
        header = clean_post_text(post.get("header"))

        if not is_clean_post(raw_tags, header + " " + clean_text):
            print(f"Пост {post_id} отсеян фильтром тегов/слов.")
            continue

        title = header or clean_text[:110] or ", ".join(raw_tags[:4]) or f"Видео с JoyReactor #{post_id}"
        rating = float(post.get("rating") or 0.0)

        candidates.append({
            "id": post_id,
            "url": f"{base_url}/post/{post_id}",
            "video_url": video_url,
            "rating": rating,
            "title": title,
        })

    candidates.sort(key=lambda x: x["rating"], reverse=True)
    return candidates


def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", file_path
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def download_video(session, video_url, output_path):
    urls_to_try = [video_url]
    if "/mp4/" in video_url and video_url.endswith(".mp4"):
        urls_to_try.append(video_url.replace("/mp4/", "/webm/").replace(".mp4", ".webm"))

    for url in urls_to_try:
        try:
            r = session.get(url, timeout=120)
            if r.status_code == 200 and len(r.content) > 15000:
                with open(output_path, "wb") as f:
                    f.write(r.content)
                return True
        except Exception:
            pass

    try:
        ydl_opts = {
            "outtmpl": output_path,
            "quiet": True,
            "no_warnings": True,
            "http_headers": {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                "Referer": get_base_url() + "/",
            },
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([video_url])
        return os.path.exists(output_path) and os.path.getsize(output_path) > 15000
    except Exception:
        return False


def compress_video_high_quality(input_path, output_path, duration):
    file_size_mb = os.path.getsize(input_path) / (1024 * 1024)
    if file_size_mb <= 24.0 and input_path.lower().endswith(".mp4"):
        os.rename(input_path, output_path)
        return

    # Сильно урезаем звук (моно 32 кбит/с), чтобы весь битрейт достался картинке
    audio_bitrate = 32
    target_total_bitrate = (TARGET_SIZE_MB * 8192) / max(duration, 1.0)
    video_bitrate = max(int(target_total_bitrate - audio_bitrate), 120)

    scale_filter = "scale='min(1280,iw)':-2" if duration <= 240 else "scale='min(960,iw)':-2"

    pass1 = [
        "ffmpeg", "-y", "-i", input_path,
        "-c:v", "libx264", "-preset", "slow", "-b:v", f"{video_bitrate}k",
        "-vf", scale_filter, "-pass", "1", "-an", "-f", "null", "/dev/null"
    ]
    pass2 = [
        "ffmpeg", "-y", "-i", input_path,
        "-c:v", "libx264", "-preset", "slow", "-b:v", f"{video_bitrate}k",
        "-maxrate", f"{int(video_bitrate * 1.3)}k", "-bufsize", f"{video_bitrate * 2}k",
        "-vf", scale_filter, "-pass", "2",
        "-c:a", "aac", "-ac", "1", "-b:a", f"{audio_bitrate}k",
        "-movflags", "+faststart", output_path
    ]
    subprocess.run(pass1, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(pass2, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def send_to_lolka(file_path, text):
    if not WEBHOOK_URL:
        raise ValueError("Секрет LOLKA_WEBHOOK_URL не задан!")

    with open(file_path, "rb") as f:
        files = {"file": ("video.mp4", f, "video/mp4")}
        payload = {"content": text}
        resp = requests.post(WEBHOOK_URL, data=payload, files=files, timeout=180)
        resp.raise_for_status()


def main():
    session = build_session()
    history = load_history()

    print("Запрашиваем Топ-12 видео за неделю через GraphQL API JoyReactor...")
    candidates = fetch_best_videos_graphql(session, history)
    print(f"Найдено чистых кандидатов с видео: {len(candidates)}")

    sent_count = 0
    for item in candidates:
        if sent_count >= TOP_COUNT:
            break

        post_id = item["id"]
        raw_file = f"raw_{post_id}.mp4"
        final_file = f"final_{post_id}.mp4"

        try:
            print(f"[{sent_count + 1}/{TOP_COUNT}] Скачиваем пост {post_id} (рейтинг +{item['rating']:.1f})...")
            if not download_video(session, item["video_url"], raw_file):
                print(f"Пост {post_id} пропущен: не удалось скачать видеофайл (возможно, это статичная картинка).")
                continue

            duration = get_duration(raw_file)
            if duration <= 0.5 or duration > MAX_DURATION:
                print(f"Пост {post_id} пропущен: длительность {duration:.1f} сек (лимит {MAX_DURATION} сек).")
                continue

            print(f"Сжимаем видео ({duration:.1f} сек) в 2 прохода...")
            compress_video_high_quality(raw_file, final_file, duration)

            final_size = os.path.getsize(final_file) / (1024 * 1024)
            if final_size > 24.5:
                print(f"Пост {post_id} слишком тяжелый после сжатия ({final_size:.2f} МБ), пропускаем.")
                continue

            caption = f"**{item['title']}**\n⭐ Рейтинг: +{item['rating']:.0f} | {item['url']}"
            send_to_lolka(final_file, caption)
            print(f"Пост {post_id} успешно отправлен в Лолку ({final_size:.2f} МБ)!")

            history.append(post_id)
            save_history(history)
            sent_count += 1
            time.sleep(5)

        except Exception as e:
            print(f"Ошибка при обработке поста {post_id}: {e}")
        finally:
            for f in (raw_file, final_file, "ffmpeg2pass-0.log", "ffmpeg2pass-0.log.mbtree"):
                if os.path.exists(f):
                    os.remove(f)

    print(f"Готово! Всего отправлено видео за запуск: {sent_count}")


if __name__ == "__main__":
    main()
