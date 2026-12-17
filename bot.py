def download_youtube_video(yt_id, output_path):
    """Скачивает видео через ytsearch1 с обходом ограничения форматов на серверах GitHub."""
    base_opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        # Ключевой фикс для куков на GitHub Actions: эмулируем мобильный/веб клиент
        "extractor_args": {
            "youtube": {
                "player_client": ["android", "mweb", "web"]
            }
        },
    }
    if os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 50:
        base_opts["cookiefile"] = COOKIES_FILE

    search_query = f"ytsearch1:{yt_id}"

    try:
        with yt_dlp.YoutubeDL(base_opts) as ydl:
            info = ydl.extract_info(search_query, download=False)
            entries = info.get("entries") or [info]
            entry = entries[0] if entries else {}
            duration = float(entry.get("duration") or 0)

            if duration <= 0 or duration > MAX_DURATION:
                return False, duration

        # Берем любой доступный видеопоток до 720p + аудио, а ffmpeg сам соберет mp4
        base_name = os.path.splitext(output_path)[0]
        dl_opts = {
            **base_opts,
            "format": "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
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

    except Exception as e:
        print(f"Ошибка при скачивании видео {yt_id}: {e}")

    return False, 0.0
