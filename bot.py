import base64
import json
import os
import re
import subprocess
import time
from datetime import datetime
import requests
import yt_dlp
from curl_cffi import requests as cffi_requests
from deep_translator import GoogleTranslator

# === НАСТРОЙКИ БОТА ===
HISTORY_FILE = "posted_ids.json"
COOKIES_FILE = "cookies.txt"
MAX_DURATION = 600        # Максимум 10 минут (600 секунд)
TARGET_SIZE_MB = 20.0     # Целевой размер видео (безопасный запас под лимит 25 МБ)
TOP_COUNT = 12            # Сколько видео отправлять за один раз
MIN_RATING = 35           # Основной порог рейтинга поста
FALLBACK_RATING = 10      # Запасной порог рейтинга (если хороших постов мало)
MAX_AGE_HOURS = 168       # За последние 7 дней (168 часов)
WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL")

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

YOUTUBE_SEARCH_TAGS = [
    "youtube", "видео", "игры", "музыка", "трейлер", "юмор", "кино",
    "geek", "анимация", "технологии", "космос", "мультфильмы",
    "видео со звуком", "наука", "фэндомы", "аниме"
]


def get_base_url():
    host = ".".join(["joyreactor", "cc"])
    return "https:" + "/" + "/" + host


def get_api_url():
    host = ".".join(["api", "joyreactor", "cc"])
    return "https:" + "/" + "/" + host + "/graphql"


def get_yt_watch_url(video_id):
    host = ".".join(["www", "youtube", "com"])
    watch_query = "watch" + chr(63) + "v" + chr(61) + video_id
    return "https:" + "/" + "/" + host + "/" + watch_query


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
        json.dump(history[-1500:], f, ensure_ascii=False, indent=2)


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
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text


def clean_joyreactor_noise(raw_text):
    if not raw_text:
        return ""
    cleaned = re.sub(r"https?://\S+", "", str(raw_text), flags=re.IGNORECASE)
    cleaned = re.sub(r"^(и\s+)?с\s+субтитрами[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^(смотреть\s+)?со\s+звуком[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^оригинал[:!.]*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned if len(cleaned) >= 12 else ""


def truncate_text(text, max_len):
    s = str(text or "").strip()
    if len(s) <= max_len:
        return s
    return re.sub(r"\s+\S*$", "", s[:max_len]) + "..."


def has_cyrillic(text):
    return bool(re.search(r"[а-яА-ЯёЁ]", str(text or "")))


def translate_to_russian(text):
    clean = str(text or "").strip()
    if not clean or has_cyrillic(clean):
        return clean
    try:
        translated = GoogleTranslator(source="auto", target="ru").translate(clean)
        return translated.strip() if translated else clean
    except Exception as e:
        print(f"Ошибка перевода: {e}", flush=True)
        return clean


def build_russian_summary(yt_title, ru_title, jr_desc, channel, tags):
    if jr_desc:
        return translate_to_russian(jr_desc)

    clean_tags = [
        t for t in (tags or [])
        if t.lower() not in ("youtube", "видео", "видео со звуком", "и с субтитрами", "гифки")
    ]
    topic_str = ", ".join(clean_tags[:3]).lower()

    if ru_title and ru_title != yt_title:
        if channel and topic_str:
            return f"Ролик с канала {channel} ({topic_str}): «{ru_title}»."
        if channel:
            return f"Видео с канала {channel}: «{ru_title}»."
        return f"Подборка недели: «{ru_title}»."

    if channel and topic_str:
        return f"Популярное видео с канала {channel} по теме: {topic_str}."
    if topic_str:
        return f"Популярный ролик недели в категориях: {topic_str}."
    if channel:
        return f"Свежее популярное видео с канала {channel}."
    return "Один из самых залайканных роликов недели на JoyReactor."


def extract_youtube_video_id(attributes, raw_text):
    for attr in (attributes or []):
        if not attr:
            continue
        if attr.get("type") == "YOUTUBE" and attr.get("value"):
            val = str(attr.get("value")).strip()
            if re.match(r"^[a-zA-Z0-9_-]{11}$", val):
                return val
            m = re.search(r"(?:v=|youtu\.be/|embed/|shorts/)([a-zA-Z0-9_-]{11})", val)
            if m:
                return m.group(1)

    text_str = str(raw_text or "")
    m_text = re.search(
        r"(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)([a-zA-Z0-9_-]{11})",
        text_str,
        re.IGNORECASE,
    )
    if m_text:
        return m_text.group(1)

    return ""


def fetch_youtube_metadata_fast(video_id):
    result = {"title": "", "channel": ""}
    host = ".".join(["www", "youtube", "com"])
    watch_url = get_yt_watch_url(video_id)
    try:
        oembed_url = "https:" + "/" + "/" + host + "/oembed" + chr(63) + "url" + chr(61) + watch_url + "&format=json"
        res = requests.get(oembed_url, timeout=10)
        if res.status_code == 200:
            data = res.json()
            result["title"] = str(data.get("title") or "").strip()
            result["channel"] = str(data.get("author_name") or "").strip()
    except Exception:
        pass
    return result


def fetch_best_youtube_posts(session, history):
    seen_ids = set(str(x) for x in history)
    base_url = get_base_url()
    api_url = get_api_url()

    post_fields = """
      id header text rating createdAt nsfw unsafe banned
      postTags { tag { name } }
      attributes {
        __typename
        ... on PostAttributeEmbed {
          type
          value
        }
      }
    """

    tag_blocks = []
    for idx, tag_name in enumerate(YOUTUBE_SEARCH_TAGS):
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
        print(f"Ошибка JoyReactor API: HTTP {resp.status_code}", flush=True)
        return []

    data = resp.json()
    if data.get("errors"):
        print("Предупреждения GraphQL:", data["errors"][:2], flush=True)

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

    print(f"Всего проверено уникальных постов: {len(unique_posts)}", flush=True)

    primary_candidates = []
    fallback_candidates = []
    seen_yt_ids = set()
    now_ts = time.time()

    for post_id, post in unique_posts.items():
        if post_id in seen_ids:
            continue

        if post.get("nsfw") or post.get("unsafe") or post.get("banned"):
            continue

        created_at = post.get("createdAt")
        if created_at:
            try:
                dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                age_hours = (now_ts - dt.timestamp()) / 3600.0
                if age_hours > MAX_AGE_HOURS:
                    continue
            except Exception:
                pass

        yt_id = extract_youtube_video_id(post.get("attributes"), post.get("text"))
        if not yt_id or yt_id in seen_yt_ids:
            continue

        rating = float(post.get("rating") or 0.0)
        if rating < FALLBACK_RATING:
            continue

        raw_tags = [
            pt["tag"]["name"].strip()
            for pt in (post.get("postTags") or [])
            if pt and pt.get("tag") and pt["tag"].get("name")
        ]
        clean_text = clean_post_text(post.get("text"))
        header = clean_post_text(post.get("header"))

        if not is_clean_post(raw_tags, header + " " + clean_text):
            continue

        seen_yt_ids.add(yt_id)
        useful_desc = clean_joyreactor_noise(clean_text)
        clean_tags = [t for t in raw_tags if t.lower() not in ("youtube", "видео", "видео со звуком", "и с субтитрами")]
        title = header or truncate_text(useful_desc, 85) or ", ".join(clean_tags[:3]) or f"YouTube видео #{post_id}"

        item = {
            "id": post_id,
            "yt_id": yt_id,
            "yt_url": get_yt_watch_url(yt_id),
            "jr_url": f"{base_url}/post/{post_id}",
            "rating": rating,
            "title": title,
            "desc": truncate_text(useful_desc, 180),
            "tags": clean_tags,
        }

        if rating >= MIN_RATING:
            primary_candidates.append(item)
        else:
            fallback_candidates.append(item)

    primary_candidates.sort(key=lambda x: x["rating"], reverse=True)
    fallback_candidates.sort(key=lambda x: x["rating"], reverse=True)

    return primary_candidates + fallback_candidates


def download_youtube_thumbnail(yt_id, thumb_path):
    if os.path.exists(thumb_path):
        os.remove(thumb_path)

    img_host = ".".join(["i", "ytimg", "com"])
    base_thumb = "https:" + "/" + "/" + img_host + "/vi/" + yt_id

    for variant in ("maxresdefault.jpg", "sddefault.jpg", "hqdefault.jpg"):
        try:
            url = f"{base_thumb}/{variant}"
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200 and len(resp.content) > 5000:
                with open(thumb_path, "wb") as f:
                    f.write(resp.content)
                return True
        except Exception:
            continue
    return False


def _try_download_mode(yt_id, output_path, use_cookies):
    base_name = os.path.splitext(output_path)[0]
    search_query = f"ytsearch1:{yt_id}"

    info_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    if use_cookies and os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 50:
        info_opts["cookiefile"] = COOKIES_FILE

    with yt_dlp.YoutubeDL(info_opts) as ydl:
        info = ydl.extract_info(search_query, download=False)
        entries = info.get("entries") or [info]
        entry = entries[0] if entries else {}
        duration = float(entry.get("duration") or 0)

        if duration <= 0 or duration > MAX_DURATION:
            return False, duration

    dl_opts = {
        **info_opts,
        "format": "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]/best",
        "merge_output_format": "mp4",
        "outtmpl": f"{base_name}.%(ext)s",
    }
    with yt_dlp.YoutubeDL(dl_opts) as ydl:
        ydl.download([search_query])

    expected_mp4 = f"{base_name}.mp4"
    if os.path.exists(expected_mp4) and os.path.getsize(expected_mp4) > 20000:
        if expected_mp4 != output_path:
            os.rename(expected_mp4, output_path)
        return True, duration

    return False, 0.0


def download_youtube_video(yt_id, output_path):
    modes = []
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 50:
        modes.append(("с куками", True))
    modes.append(("без куков", False))

    for label, use_cookies in modes:
        try:
            ok, duration = _try_download_mode(yt_id, output_path, use_cookies)
            if ok:
                return True, duration
            if duration > MAX_DURATION:
                return False, duration
        except Exception as e:
            print(f"Попытка ({label}) для {yt_id} не удалась: {e}", flush=True)

    return False, 0.0


def attach_thumbnail_to_mp4(video_path, thumb_path, output_path):
    if not thumb_path or not os.path.exists(thumb_path):
        if video_path != output_path:
            os.rename(video_path, output_path)
        return

    cmd = [
        "ffmpeg", "-y",
        "-i", video_path,
        "-i", thumb_path,
        "-map", "0:v:0",
        "-map", "0:a?",
        "-map", "1:v:0",
        "-c", "copy",
        "-c:v:1", "mjpeg",
        "-disposition:v:1", "attached_pic",
        "-movflags", "+faststart",
        output_path
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode != 0 or not os.path.exists(output_path):
        print("Не удалось вшить обложку, оставляем видео без attached_pic.", flush=True)
        if video_path != output_path:
            os.rename(video_path, output_path)


def prepare_video_for_lolka(input_path, output_path, duration, thumb_path=None):
    for f in (output_path, f"temp_encoded_{os.path.basename(output_path)}"):
        if os.path.exists(f):
            os.remove(f)

    temp_video = f"temp_encoded_{os.path.basename(output_path)}"
    raw_size_mb = os.path.getsize(input_path) / (1024 * 1024)

    if raw_size_mb <= TARGET_SIZE_MB:
        print(f"Исходник уже весит {raw_size_mb:.2f} МБ (<= {TARGET_SIZE_MB} МБ), отправляем без раздувания.", flush=True)
        os.rename(input_path, temp_video)
    else:
        print(f"Исходник весит {raw_size_mb:.2f} МБ, сжимаем в 2 прохода до {TARGET_SIZE_MB} МБ...", flush=True)
        audio_bitrate = 64
        target_total_bitrate = (TARGET_SIZE_MB * 8192) / max(duration, 1.0) * 0.92
        video_bitrate = max(int(target_total_bitrate - audio_bitrate), 180)

        scale_filter = "scale='min(1280,iw)':-2" if duration <= 240 else "scale='min(960,iw)':-2"

        pass1 = [
            "ffmpeg", "-y", "-i", input_path,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-b:v", f"{video_bitrate}k",
            "-vf", scale_filter, "-pass", "1", "-an", "-f", "null", "/dev/null"
        ]
        pass2 = [
            "ffmpeg", "-y", "-i", input_path,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-b:v", f"{video_bitrate}k",
            "-maxrate", f"{int(video_bitrate * 1.25)}k", "-bufsize", f"{video_bitrate * 2}k",
            "-vf", scale_filter, "-pass", "2",
            "-c:a", "aac", "-b:a", f"{audio_bitrate}k",
            "-movflags", "+faststart", temp_video
        ]
        subprocess.run(pass1, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(pass2, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    attach_thumbnail_to_mp4(temp_video, thumb_path, output_path)
    if os.path.exists(temp_video):
        os.remove(temp_video)


def get_rank_badge(rank_index):
    if rank_index == 0:
        return "🥇 1 место"
    if rank_index == 1:
        return "🥈 2 место"
    if rank_index == 2:
        return "🥉 3 место"
    if rank_index < 10:
        return f"🔥 #{rank_index + 1}"
    return f"🎬 #{rank_index + 1}"


def send_video_to_lolka(file_path, text):
    if not WEBHOOK_URL:
        raise ValueError("Секрет LOLKA_WEBHOOK_URL не задан!")

    filename = "joyreactor_top.mp4"
    payload = {
        "content": text,
        "attachments": [
            {
                "id": 0,
                "filename": filename
            }
        ]
    }
    with open(file_path, "rb") as f:
        files = {
            "files[0]": (filename, f, "video/mp4")
        }
        resp = requests.post(
            WEBHOOK_URL,
            data={"payload_json": json.dumps(payload, ensure_ascii=False)},
            files=files,
            timeout=180
        )
    resp.raise_for_status()


def main():
    print("Запуск скрипта парсера JoyReactor...", flush=True)
    session = build_session()
    history = load_history()

    if os.path.exists(COOKIES_FILE):
        print(f"Файл cookies.txt найден (размер: {os.path.getsize(COOKIES_FILE)} байт).", flush=True)
    else:
        print("ВНИМАНИЕ: файл cookies.txt не найден!", flush=True)

    print("Ищем Топ-12 лучших YouTube-видео за неделю на JoyReactor...", flush=True)
    candidates = fetch_best_youtube_posts(session, history)
    print(f"Найдено подходящих постов: {len(candidates)}", flush=True)

    sent_count = 0
    for item in candidates:
        if sent_count >= TOP_COUNT:
            break

        post_id = item["id"]
        raw_file = f"raw_{post_id}.mp4"
        final_file = f"final_{post_id}.mp4"
        thumb_file = f"thumb_{post_id}.jpg"
        badge = get_rank_badge(sent_count)

        try:
            print(f"[{sent_count + 1}/{TOP_COUNT}] Обрабатываем пост {post_id} (рейтинг +{item['rating']:.0f})...", flush=True)
            yt_meta = fetch_youtube_metadata_fast(item["yt_id"])
            raw_title = yt_meta.get("title") or item["title"]
            ru_title = translate_to_russian(raw_title)
            channel_str = f" ({yt_meta['channel']})" if yt_meta.get("channel") else ""

            ok, duration = download_youtube_video(item["yt_id"], raw_file)

            if not ok:
                print(f"Пост {post_id} пропущен (длительность > {MAX_DURATION} сек или YouTube не отдал видео).", flush=True)
                continue

            has_thumb = download_youtube_thumbnail(item["yt_id"], thumb_file)
            prepare_video_for_lolka(raw_file, final_file, duration, thumb_file if has_thumb else None)
            final_size = os.path.getsize(final_file) / (1024 * 1024)

            if final_size > 24.5:
                print(f"Пост {post_id} слишком тяжелый после сжатия ({final_size:.2f} МБ), пропускаем.", flush=True)
                continue

            ru_desc = build_russian_summary(
                yt_title=raw_title,
                ru_title=ru_title,
                jr_desc=item["desc"],
                channel=yt_meta.get("channel", ""),
                tags=item.get("tags", []),
            )

            jr_link = "[Пост]" + chr(40) + chr(60) + item["jr_url"] + chr(62) + chr(41)
            yt_link = "[YouTube]" + chr(40) + chr(60) + item["yt_url"] + chr(62) + chr(41)
            caption_parts = [f"{badge} — **{ru_title}**{channel_str}"]
            if ru_desc:
                caption_parts.append(ru_desc)
            caption_parts.append(f"⭐ Рейтинг: +{item['rating']:.0f} | {jr_link} | {yt_link}")

            send_video_to_lolka(final_file, "\n".join(caption_parts))
            print(f"Пост {post_id} успешно отправлен в Лолку ({final_size:.2f} МБ)!", flush=True)

            history.append(post_id)
            save_history(history)
            sent_count += 1
            time.sleep(5)

        except Exception as e:
            print(f"Ошибка при обработке поста {post_id}: {e}", flush=True)
        finally:
            for f in (raw_file, final_file, thumb_file, f"temp_encoded_{final_file}", "ffmpeg2pass-0.log", "ffmpeg2pass-0.log.mbtree"):
                if os.path.exists(f):
                    os.remove(f)

    print(f"Готово! Всего отправлено видео за запуск: {sent_count}", flush=True)


if __name__ == "__main__":
    main()
