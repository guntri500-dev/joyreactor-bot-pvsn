import http.cookiejar
import json
import os
import re
import subprocess
import time
import requests
import yt_dlp
from bs4 import BeautifulSoup

HISTORY_FILE = "posted_ids.json"
COOKIES_FILE = "cookies.txt"
MAX_DURATION = 600        # Максимум 10 минут (600 секунд)
TARGET_SIZE_MB = 23.0     # Целевой размер сжатия под лимит 25 МБ
TOP_COUNT = 12            # Топ-12 видео за один раз
PAGES_TO_SCAN = 10        # Сколько страниц раздела «Лучшее» просматривать
WEBHOOK_URL = os.environ.get("LOLKA_WEBHOOK_URL")

# Черный список запрещенных слов и тегов (в нижнем регистре)
BANNED_KEYWORDS = [
    "nsfw", "эротика", "сиськи", "попа", "жопа", "ню", "nude", "hentai", "хентай",
    "r34", "rule 34", "порно", "porn", "секс", "sex", "furry", "фурри", "ecchi", "этти",
    "bdsm", "бдсм", "fetish", "фетиш", "boobs", "ass", "pussy", "dick", "penis",
    "политота", "политика", "politics", "война", "war", "сво", "украина", "ukraine",
    "россия", "путин", "зеленский", "навальный", "выборы", "митинг", "протест",
    "муслим", "мусульманин", "мусульмане", "ислам", "muslim", "islam", "аллах", "коран",
    "религия", "церковь", "христианство", "иудаизм", "мечеть", "джихад", "теракт",
    "жесть", "кровь", "расчлененка", "смерть", "труп", "убийство", "авария", "дтп",
    "горе", "gore", "насилие", "драка", "избиение", "суицид", "травма", "перелом",
    "мерзость", "фу бля", "глисты", "паразиты", "гной", "рвота", "фекалии", "говно"
]


def get_base_url():
    return "https:" + "/" + "/" + "joyreactor.cc"


def build_session():
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": get_base_url() + "/",
    })
    if os.path.exists(COOKIES_FILE):
        try:
            cj = http.cookiejar.MozillaCookieJar(COOKIES_FILE)
            cj.load(ignore_discard=True, ignore_expires=True)
            session.cookies.update(cj)
            print("Куки успешно загружены из cookies.txt")
        except Exception as e:
            print(f"Не удалось прочитать cookies.txt: {e}")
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
    combined = (" ".join(tags) + " " + text).lower()
    for bad in BANNED_KEYWORDS:
        if bad in combined:
            return False
    return True


def normalize_url(url):
    if not url:
        return None
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return get_base_url() + url
    return url


def extract_video_url(post_div):
    for source in post_div.find_all("source"):
        src = source.get("src", "")
        if any(ext in src.lower() for ext in (".mp4", ".webm")):
            return normalize_url(src)

    for video in post_div.find_all("video"):
        src = video.get("src", "")
        if any(ext in src.lower() for ext in (".mp4", ".webm")):
            return normalize_url(src)

    for a in post_div.find_all("a", href=True):
        href = a["href"]
        if any(ext in href.lower() for ext in (".mp4", ".webm")):
            return normalize_url(href)

    return None


def parse_best_posts(session, history):
    candidates = []
    seen_ids = set(history)
    base_url = get_base_url()

    resp = session.get(base_url + "/best", timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    current_page = None
    next_link = soup.select_one("a.next, div.pagination a")
    if next_link and next_link.get("href"):
        m = re.search(r"/best/(\d+)", next_link["href"])
        if m:
            current_page = int(m.group(1)) + 1

    for step in range(PAGES_TO_SCAN):
        if step > 0:
            if current_page and (current_page - step) > 0:
                url = f"{base_url}/best/{current_page - step}"
                r = session.get(url, timeout=30)
                if r.status_code != 200:
                    break
                soup = BeautifulSoup(r.text, "html.parser")
            else:
                break

        posts = soup.select("div.postContainer")
        if not posts:
            break

        for post in posts:
            raw_id = post.get("id", "")
            post_id = raw_id.replace("postContainer", "").strip()
            if not post_id or post_id in seen_ids:
                continue

            video_url = extract_video_url(post)
            if not video_url:
                continue

            tags = [t.get_text(strip=True) for t in post.select("h2.taglist a, div.taglist a")]
            content_el = post.select_one("div.post_content")
            post_text = content_el.get_text(" ", strip=True) if content_el else ""

            if not is_clean_post(tags, post_text):
                print(f"Пост {post_id} отсеян фильтром тегов/слов.")
                continue

            rating = 0.0
            rating_el = post.select_one("span.post_rating")
            if rating_el:
                nums = re.findall(r"[-+]?\d*\.\d+|\d+", rating_el.get_text())
                if nums:
                    rating = float(nums[0])

            title = post_text[:120].strip() if post_text else ", ".join(tags[:4])
            if not title:
                title = f"Видео с JoyReactor #{post_id}"

            seen_ids.add(post_id)
            candidates.append({
                "id": post_id,
                "url": f"{base_url}/post/{post_id}",
                "video_url": video_url,
                "rating": rating,
                "title": title,
            })

        time.sleep(1.5)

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


def download_video(video_url, output_path):
    ydl_opts = {
        "outtmpl": output_path,
        "quiet": True,
        "no_warnings": True,
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Referer": get_base_url() + "/",
        },
    }
    if os.path.exists(COOKIES_FILE):
        ydl_opts["cookiefile"] = COOKIES_FILE

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([video_url])


def compress_video_high_quality(input_path, output_path, duration):
    file_size_mb = os.path.getsize(input_path) / (1024 * 1024)
    if file_size_mb <= 24.0 and input_path.lower().endswith(".mp4"):
        os.rename(input_path, output_path)
        return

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

    print("Сканируем раздел Лучшее на JoyReactor...")
    candidates = parse_best_posts(session, history)
    print(f"Найдено чистых кандидатов с видео: {len(candidates)}")

    sent_count = 0
    for item in candidates:
        if sent_count >= TOP_COUNT:
            break

        post_id = item["id"]
        raw_file = f"raw_{post_id}.mp4"
        final_file = f"final_{post_id}.mp4"

        try:
            print(f"[{sent_count + 1}/{TOP_COUNT}] Скачиваем пост {post_id} (рейтинг +{item['rating']})...")
            download_video(item["video_url"], raw_file)

            if not os.path.exists(raw_file):
                continue

            duration = get_duration(raw_file)
            if duration <= 0 or duration > MAX_DURATION:
                print(f"Пост {post_id} пропущен: длительность {duration:.1f} сек (лимит {MAX_DURATION} сек).")
                continue

            print(f"Сжимаем видео ({duration:.1f} сек) в 2 прохода...")
            compress_video_high_quality(raw_file, final_file, duration)

            final_size = os.path.getsize(final_file) / (1024 * 1024)
            if final_size > 24.5:
                print(f"Пост {post_id} слишком тяжелый после сжатия ({final_size:.2f} МБ), пропускаем.")
                continue

            caption = f"**{item['title']}**\nРейтинг: +{item['rating']} | {item['url']}"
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
