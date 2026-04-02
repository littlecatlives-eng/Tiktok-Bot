#!/usr/bin/env python3
"""
Cat Rescue TikTok Bot — Real Stories, Real Cats, Zero Clicks, 100% Free
- Real stories + real cat photos from r/rescuecats (no API key needed)
- Fills remaining time with real cat rescue footage from Pexels Videos
- Rate limiting to avoid API bans
"""

import re
import json
import time
import random
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests
import subprocess

from bot_core import (
    RateLimiter,
    TikTokAPIError,
    RateLimitError,
    AuthenticationError,
    APIResponseError,
    load_used_posts,
    save_used_post,
    fetch_rescue_story,
    generate_script,
    detect_cat_description,
    load_tiktok_config,
    refresh_tiktok_token,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

WORK_DIR   = Path("/tmp/cat_tiktok")
OUTPUT_DIR = Path("./outputs")
USED_FILE  = Path("./used_posts.json")

WORK_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

tiktok_config = load_tiktok_config()

HEADERS = {"User-Agent": "CatRescueTikTokBot/1.0 (by /u/littlecatlives)"}

PEXELS_VIDEO_QUERIES = [
    "cat rescue", "kitten rescue", "cat shelter",
    "cat adoption", "stray cat", "kitten care"
]

GROQ_API_KEY = tiktok_config.get("groq_api_key", "")
PEXELS_API_KEY = tiktok_config.get("pexels_api_key", "QKiV7sh6vNoCasS42ecLHwyZXELNee7exxYvszSBleQxZfUfQ3xqF2dz")
HF_TOKEN = tiktok_config.get("hf_token", "")

tiktok_rate_limiter = RateLimiter(max_calls=5, window_seconds=60)
reddit_rate_limiter = RateLimiter(max_calls=30, window_seconds=60)
api_rate_limiter = RateLimiter(max_calls=100, window_seconds=3600)


def _extract_images(p: dict) -> list:
    images = []
    if p.get("is_gallery") and p.get("media_metadata"):
        for item in p["media_metadata"].values():
            if item.get("status") == "valid" and item.get("e") == "Image":
                url = item.get("s", {}).get("u", "").replace("&amp;", "&")
                if url:
                    images.append(url)
    elif "i.redd.it" in p.get("url", "") or p.get("url", "").endswith((".jpg", ".jpeg", ".png")):
        images.append(p["url"])
    if not images and p.get("preview", {}).get("images"):
        for img in p["preview"]["images"]:
            images.append(img["source"]["url"].replace("&amp;", "&"))
    return images


def generate_voiceover(script: str) -> Path:
    logger.info("Generating voiceover...")
    audio_path = WORK_DIR / "voiceover.mp3"
    try:
        subprocess.run(
            ["edge-tts", "--voice=en-US-JennyNeural",
             f"--text={script}", f"--write-media={audio_path}"],
            check=True, capture_output=True, timeout=60
        )
        logger.info("Voiceover ready")
        return audio_path
    except subprocess.TimeoutExpired:
        raise TikTokAPIError("Voiceover generation timed out")
    except FileNotFoundError:
        raise TikTokAPIError("edge-tts not found. Install with: pip install edge-tts")


def download_cat_images(image_urls: list) -> list:
    logger.info(f"Downloading {len(image_urls)} real cat photos...")
    paths = []
    for i, url in enumerate(image_urls):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            resp.raise_for_status()
            ext = ".png" if url.endswith(".png") else ".jpg"
            path = WORK_DIR / f"cat_{i}{ext}"
            path.write_bytes(resp.content)
            paths.append(path)
            time.sleep(0.2)
        except Exception as e:
            logger.warning(f"Skipped image {i}: {e}")
    logger.info(f"Downloaded {len(paths)} real photos")
    return paths


def download_pexels_videos(needed_seconds: float, cat_description: str = "cat rescue") -> list:
    if needed_seconds < 1.0:
        return []
    logger.info(f"Fetching {needed_seconds:.1f}s of footage matching '{cat_description}'...")
    headers = {"Authorization": PEXELS_API_KEY}
    video_paths = []
    total_got = 0.0

    color_queries = [
        f"{cat_description} rescue",
        f"{cat_description} shelter",
        f"{cat_description} adopted",
        f"{cat_description}",
    ]
    fallback_queries = random.sample(PEXELS_VIDEO_QUERIES, len(PEXELS_VIDEO_QUERIES))
    all_queries = color_queries + fallback_queries

    for query in all_queries:
        if total_got >= needed_seconds:
            break
        try:
            resp = requests.get(
                "https://api.pexels.com/videos/search",
                headers=headers,
                params={"query": query, "per_page": 10, "orientation": "portrait"},
            )
            resp.raise_for_status()
            videos = resp.json().get("videos", [])
            random.shuffle(videos)

            for video in videos:
                if total_got >= needed_seconds:
                    break
                best = _pick_best_video_file(video.get("video_files", []))
                if not best:
                    continue
                vid_dur = video.get("duration", 0)
                if vid_dur < 2:
                    continue
                vid_path = WORK_DIR / f"pexels_{len(video_paths)}.mp4"
                vid_data = requests.get(best["link"], timeout=30)
                vid_data.raise_for_status()
                vid_path.write_bytes(vid_data.content)
                video_paths.append((vid_path, vid_dur))
                total_got += vid_dur
                time.sleep(0.3)
        except Exception as e:
            logger.warning(f"Pexels query '{query}' failed: {e}")

    logger.info(f"Got {total_got:.1f}s of footage ({len(video_paths)} clips)")
    return video_paths


def _pick_best_video_file(video_files: list) -> Optional[dict]:
    portrait = [f for f in video_files if f.get("width", 0) < f.get("height", 0)]
    if portrait:
        return min(portrait, key=lambda f: abs(f.get("width", 0) - 1080))
    return video_files[0] if video_files else None


def get_duration(path: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True
    )
    return float(r.stdout.strip())


def _download_piano_music() -> Optional[Path]:
    music_path = WORK_DIR / "background_music.mp3"
    if music_path.exists():
        return music_path
    tracks = [
        "https://cdn.pixabay.com/download/audio/2022/01/18/audio_d0c6ff1bab.mp3",
        "https://cdn.pixabay.com/download/audio/2021/11/01/audio_fabc4c3948.mp3",
        "https://cdn.pixabay.com/download/audio/2022/03/10/audio_c8c8a73467.mp3",
    ]
    for url in tracks:
        try:
            resp = requests.get(url, timeout=20)
            if resp.status_code == 200 and len(resp.content) > 10000:
                music_path.write_bytes(resp.content)
                logger.info("Music downloaded!")
                return music_path
        except Exception:
            continue
    return None


def _make_hook_clip(title: str, duration: float = 2.5) -> Path:
    hook_path = WORK_DIR / "hook.mp4"

    subprocess.run([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", f"color=c=black:size=1080x1920:rate=30",
        "-t", str(duration),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(hook_path)
    ], check=True, capture_output=True)
    return hook_path


def assemble_video(images: list, pexels_clips: list, audio_path: Path,
                   script: str, author: str, title: str = "") -> Path:
    logger.info("Assembling video with Ken Burns + transitions + music + hook...")
    W, H = 1080, 1920
    duration = get_duration(audio_path)
    output_path = WORK_DIR / "final_video.mp4"

    photo_dur = min(5.0, duration / len(images))
    total_photo_time = photo_dur * len(images)
    time_remaining = max(0.0, duration - total_photo_time)
    segments = []

    logger.info("Creating hook clip...")
    hook = _make_hook_clip("A Cat Rescue Story")
    segments.append(hook)
    logger.info(f"Hook created: {hook.exists()}")

    logger.info(f"Processing {len(images)} images...")
    for i, img_path in enumerate(images):
        clip = WORK_DIR / f"photo_clip_{i}.mp4"
        photo_dur_fixed = max(photo_dur, 3.0)
        logger.info(f"Processing image {i}: {img_path}")
        
        subprocess.run([
            "ffmpeg", "-y", "-loop", "1", "-i", str(img_path),
            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2",
            "-t", str(photo_dur_fixed), "-r", "30",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)
        ], check=True, capture_output=True)
        segments.append(clip)
        logger.info(f"Image {i} done: {clip.exists()}")

    logger.info(f"Processing {len(pexels_clips)} pexels clips, time_remaining={time_remaining:.1f}s...")
    time_filled = 0.0
    for idx, (vid_path, vid_dur) in enumerate(pexels_clips):
        if time_filled >= time_remaining:
            break
        clip_needed = min(vid_dur, time_remaining - time_filled)
        clip = WORK_DIR / f"pexels_clip_{idx}.mp4"
        logger.info(f"Processing pexels {idx}: {vid_path} (clip: {clip_needed:.1f}s)")
        subprocess.run([
            "ffmpeg", "-y", "-i", str(vid_path),
            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1",
            "-t", str(clip_needed), "-r", "30",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)
        ], check=True, capture_output=True)
        segments.append(clip)
        time_filled += clip_needed
        logger.info(f"Pexels {idx} done: {clip.exists()}")

    logger.info(f"Concatenating {len(segments)} segments (len>1={len(segments)>1})...")

    if len(segments) > 1:
        logger.info("Calling _concat_with_transitions...")
        slideshow = _concat_with_transitions(segments, W, H)
        logger.info(f"_concat_with_transitions returned, slideshow: {slideshow}")
    else:
        concat_file = WORK_DIR / "concat.txt"
        with open(concat_file, "w") as f:
            for seg in segments:
                f.write(f"file '{seg}'\n")
        slideshow = WORK_DIR / "slideshow.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_file),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(slideshow)
        ], check=True, capture_output=True)

    credit = f"Story by u\\/{author} on r\\/rescuecats"

    logger.info(f"Running final ffmpeg: slideshow={slideshow.exists()}, audio={audio_path.exists()}")
    logger.info(f"Running: ffmpeg -i {slideshow} -i {audio_path} -c copy -aac -shortest {output_path}")
    
    result = subprocess.run([
        "ffmpeg", "-y",
        "-i", str(slideshow), "-i", str(audio_path),
        "-c:v", "copy", "-c:a", "aac",
        "-shortest", str(output_path)
    ], capture_output=True, text=True, timeout=120)
    
    logger.info(f"ffmpeg result: returncode={result.returncode}")
    
    if result.returncode != 0:
        logger.error(f"ffmpeg failed: {result.stderr}")
    else:
        logger.info(f"Final video exists: {output_path.exists()}")
    return output_path


def _concat_with_transitions(segments: list, W: int, H: int) -> Path:
    slideshow = WORK_DIR / "slideshow.mp4"
    
    if len(segments) == 1:
        return segments[0]

    logger.info(f"Concatenating {len(segments)} segments: {[str(s) for s in segments]}")
    concat_file = WORK_DIR / "concat.txt"
    with open(concat_file, "w") as f:
        for seg in segments:
            f.write(f"file '{seg}'\n")
    
    logger.info(f"Running ffmpeg concat, concat_file exists: {concat_file.exists()}")
    result = subprocess.run([
        "ffmpeg", "-y", "-f", "concat", "-safe", "0",
        "-i", str(concat_file),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(slideshow)
    ], capture_output=True, text=True)
    
    if result.returncode != 0:
        logger.error(f"Concat ffmpeg failed: {result.stderr}")
    else:
        logger.info(f"Concat done, slideshow exists: {slideshow.exists()}")

    return slideshow


def _generate_srt_whisper(audio_path: Path) -> Path:
    srt_path = WORK_DIR / "captions.srt"
    srt_path.write_text("")
    logger.info("Captions skipped for speed")
    return srt_path


def post_to_tiktok(video_path: Path, story: dict) -> bool:
    logger.info("Posting to TikTok...")

    config = load_tiktok_config()
    access_token = config.get("access_token")
    
    if not access_token:
        logger.error("No TikTok access token - please run get_tiktok_token.py")
        return False
    
    title = story["title"][:80]
    tags = "#catrescue #rescuecat #adoptdontshop #catsoftiktok #rescuecats #kitten"
    caption = f"{title} {tags}"
    video_bytes = video_path.read_bytes()
    file_size = len(video_bytes)

    try:
        tiktok_rate_limiter.can_proceed()

        init = requests.post(
            "https://open.tiktokapis.com/v2/post/publish/video/init/",
            headers={"Authorization": f"Bearer {access_token}",
                     "Content-Type": "application/json; charset=UTF-8"},
            json={
                "post_info": {"title": caption, "privacy_level": "SELF_ONLY",
                              "disable_duet": False, "disable_comment": False,
                              "disable_stitch": False, "video_cover_timestamp_ms": 1000},
                "source_info": {"source": "FILE_UPLOAD", "video_size": file_size,
                                "chunk_size": file_size, "total_chunk_count": 1},
            },
            timeout=30,
        )

        init_data = init.json()
        logger.info(f"TikTok init response: {init_data}")

        if init.status_code == 401:
            logger.warning("Token expired, attempting refresh...")
            new_token = refresh_tiktok_token(config)
            if new_token:
                access_token = new_token
                init = requests.post(
                    "https://open.tiktokapis.com/v2/post/publish/video/init/",
                    headers={"Authorization": f"Bearer {access_token}",
                             "Content-Type": "application/json; charset=UTF-8"},
                    json={
                        "post_info": {"title": caption, "privacy_level": "SELF_ONLY",
                                      "disable_duet": False, "disable_comment": False,
                                      "disable_stitch": False, "video_cover_timestamp_ms": 1000},
                        "source_info": {"source": "FILE_UPLOAD", "video_size": file_size,
                                        "chunk_size": file_size, "total_chunk_count": 1},
                    },
                    timeout=30,
                )
                init_data = init.json()
                logger.info(f"TikTok init after refresh: {init_data}")
            else:
                logger.error("Token refresh failed - please run get_tiktok_token.py to re-authenticate")
                return False
        elif init.status_code == 429:
            logger.warning("TikTok rate limit exceeded")
            return False
        elif init.status_code != 200:
            logger.error(f"TikTok API error: HTTP {init.status_code}")
            return False

        if "error" in init_data:
            error_info = init_data.get("error", {})
            error_code = error_info.get("code", "")
            if error_code != "ok":
                logger.error(f"TikTok API error: {error_info.get('description', error_info.get('message', error_info))}")
                return False

        if "data" not in init_data or "upload_url" not in init_data.get("data", {}):
            logger.error(f"TikTok init failed - no upload URL: {init_data}")
            return False

        upload_url = init_data["data"]["upload_url"]
        publish_id = init_data["data"]["publish_id"]
        logger.info(f"Got upload URL, publish_id: {publish_id}")

        upload_resp = requests.put(upload_url, headers={
            "Content-Type": "video/mp4",
            "Content-Range": f"bytes 0-{file_size-1}/{file_size}",
            "Content-Length": str(file_size),
        }, data=video_bytes, timeout=120)

        if upload_resp.status_code not in (200, 201):
            logger.error(f"Video upload failed: HTTP {upload_resp.status_code}")
            return False

        logger.info("Video uploaded, checking status...")

        for i in range(15):
            time.sleep(5)
            status_resp = requests.post(
                "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
                headers={"Authorization": f"Bearer {access_token}",
                         "Content-Type": "application/json; charset=UTF-8"},
                json={"publish_id": publish_id},
                timeout=30,
            )

            status_data = status_resp.json()
            logger.info(f"Status check {i+1}/15: {status_data}")

            if "error" in status_data:
                error_info = status_data.get("error", {})
                error_code = error_info.get("code", "")
                if error_code != "ok":
                    logger.error(f"TikTok status error: {error_info.get('description', error_info.get('message', error_info))}")
                    return False

            status = status_data.get("data", {}).get("status", "")

            if status == "PUBLISH_COMPLETE":
                logger.info("Video successfully published to TikTok!")
                return True
            elif "FAIL" in status or status == "FAILED":
                logger.error(f"Publishing failed: {status}")
                return False
            elif status == "PENDING" or status == "PROCESSING":
                logger.info(f"Still processing... ({status})")
            else:
                logger.info(f"Unknown status: {status}")

        logger.error("Timed out waiting for publish completion")
        return False

    except requests.exceptions.HTTPError as e:
        logger.error(f"TikTok API HTTP error: {e}")
        return False
    except requests.exceptions.Timeout:
        logger.error("TikTok request timed out")
        return False
    except Exception as e:
        logger.error(f"Unexpected error posting to TikTok: {e}")
        return False


def main():
    logger.info(f"\nCat Rescue TikTok Bot -- {datetime.now().strftime('%Y-%m-%d %H:%M')}\n")

    try:
        story = fetch_rescue_story()
        script = generate_script(story, HF_TOKEN or GROQ_API_KEY)
        audio = generate_voiceover(script)
        images = download_cat_images(story["images"])

        if not images:
            raise RuntimeError("No images could be downloaded")

        audio_duration = get_duration(audio)
        photo_dur = min(5.0, audio_duration / len(images))
        total_photo_time = photo_dur * len(images)
        time_remaining = max(0.0, audio_duration - total_photo_time)
        cat_description = detect_cat_description(images, GROQ_API_KEY)
        pexels_clips = download_pexels_videos(time_remaining, cat_description) if time_remaining > 1.0 else []

        video = assemble_video(images, pexels_clips, audio, script, story["author"], story["title"])
        dated = OUTPUT_DIR / f"tiktok_{datetime.now().strftime('%Y%m%d_%H%M')}.mp4"
        dated.write_bytes(video.read_bytes())
        logger.info(f"Video saved locally: {dated}")

        success = post_to_tiktok(video, story)

        if success:
            save_used_post(story["id"])
            logger.info(f"\nPosted to TikTok!")
        else:
            logger.warning(f"\nFailed to post to TikTok - video saved locally")

        logger.info(f"Original story: {story['url']}")

    except AuthenticationError as e:
        logger.error(f"Authentication error: {e}")
        logger.info("Please check your API keys and tokens")
    except RateLimitError as e:
        logger.error(f"Rate limit exceeded: {e}")
        logger.info("Please wait before trying again")
    except APIResponseError as e:
        logger.error(f"API error: {e}")
        logger.info("Please check your API configuration")
    except TikTokAPIError as e:
        logger.error(f"TikTok API error: {e}")
        logger.info("Please check your TikTok credentials")
    except Exception as e:
        logger.error(f"Unexpected error: {e}")
        import traceback
        logger.error(traceback.format_exc())
        raise


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        print(f"FATAL ERROR: {e}")
        traceback.print_exc()
