#!/usr/bin/env python3
"""
Cat Rescue TikTok Bot - Core Module
Real Stories, Real Cats, Zero Clicks, 100% Free
"""

import json
import time
import logging
from pathlib import Path
from typing import Optional
from threading import Lock

import requests
from huggingface_hub import InferenceClient

WORK_DIR   = Path("/tmp/cat_tiktok")
OUTPUT_DIR = Path("./outputs")
USED_FILE  = Path("./used_posts.json")

WORK_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {"User-Agent": "CatRescueTikTokBot/1.0 (by /u/littlecatlives)"}

PEXELS_VIDEO_QUERIES = [
    "cat rescue", "kitten rescue", "cat shelter",
    "cat adoption", "stray cat", "kitten care"
]

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class TikTokAPIError(Exception):
    pass


class RateLimitError(TikTokAPIError):
    pass


class AuthenticationError(TikTokAPIError):
    pass


class APIResponseError(TikTokAPIError):
    pass


class RateLimiter:
    """Rate limiter to prevent API bans"""

    def __init__(self, max_calls: int = 10, window_seconds: int = 60, blocking: bool = False):
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self.blocking = blocking
        self.calls = []
        self.lock = Lock()

    def can_proceed(self) -> bool:
        with self.lock:
            now = time.time()
            self.calls = [t for t in self.calls if now - t < self.window_seconds]

            if len(self.calls) >= self.max_calls:
                if self.blocking:
                    sleep_time = self.window_seconds - (now - self.calls[0])
                    if sleep_time > 0:
                        logger.warning(f"Rate limit reached. Sleeping for {sleep_time:.1f}s")
                        time.sleep(sleep_time)
                        self.calls = [t for t in self.calls if time.time() - t < self.window_seconds]
                else:
                    return False

            self.calls.append(time.time())
            return True

    def reset(self):
        with self.lock:
            self.calls = []


def load_used_posts() -> set:
    if USED_FILE.exists():
        return set(json.loads(USED_FILE.read_text()))
    return set()


def save_used_post(post_id: str):
    used = load_used_posts()
    used.add(post_id)
    USED_FILE.write_text(json.dumps(list(used)))


def fetch_rescue_story() -> dict:
    logger.info("Finding a real rescue story on r/rescuecats...")
    used = load_used_posts()

    CAT_KEYWORDS = [
        "cat", "kitten", "kitty", "feline", "tabby", "calico", "stray", "feral"
    ]
    HAPPY_KEYWORDS = [
        "rescued", "adopted", "forever home", "found home", "saved", "healed",
        "recovering", "thriving", "safe", "happy", "update", "success",
        "transformation", "before and after", "doing well", "healthy now",
        "found family", "new home", "loving home", "fixed", "neutered", "spayed"
    ]
    BLOCK_KEYWORDS = [
        "please help", "gofundme", "fundrais", "donation", "needs money",
        "euthanize", "put down", "died", "passing", "cancer", "surgery needed",
        "emergency", "critical", "help needed", "crowdfund", "venmo", "paypal",
        "donate", "ct scan", "vet bill", "expensive", "inmate", "prison", "jail",
        "human", "person", "people", "man", "woman", "boy", "girl", "child",
        "baby", "dog", "puppy", "parrot", "bird", "rabbit", "hamster",
        "amazon", "wishlist",
    ]

    for timeframe in ["week", "month", "year", "all"]:
        url = f"https://www.reddit.com/r/rescuecats/top.json?t={timeframe}&limit=100"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            resp.raise_for_status()
        except Exception as e:
            logger.warning(f"Reddit fetch failed ({timeframe}): {e}, retrying...")
            time.sleep(5)
            continue

        try:
            posts = resp.json()["data"]["children"]
        except (KeyError, ValueError) as e:
            logger.warning(f"Invalid Reddit response: {e}")
            continue

        for post_data in posts:
            p = post_data["data"]
            post_id = p["id"]

            if post_id in used:
                continue

            body = p.get("selftext", "").strip()
            title = p.get("title", "").lower()
            text = (title + " " + body.lower())

            if any(kw in title for kw in BLOCK_KEYWORDS):
                continue
            if any(kw in text for kw in BLOCK_KEYWORDS):
                continue

            if len(body) < 100 or body in ("[deleted]", "[removed]"):
                continue

            if not any(kw in text for kw in CAT_KEYWORDS):
                continue

            if not any(kw in text for kw in HAPPY_KEYWORDS):
                continue

            images = _extract_images(p)
            if not images:
                continue

            try:
                test = requests.get(images[0], headers=HEADERS, timeout=5)
                test.raise_for_status()
                if len(test.content) < 5000:
                    continue
            except:
                continue

            logger.info(f"Found: '{p['title'][:60]}' by u/{p['author']} ({len(images)} photos)")
            return {
                "id": post_id,
                "title": p["title"],
                "body": body,
                "author": p["author"],
                "images": images,
                "url": f"https://reddit.com{p['permalink']}",
            }

        time.sleep(2)

    raise RuntimeError("No suitable unused posts found — try again tomorrow")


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


def generate_script(story: dict, api_key: str) -> str:
    logger.info("Rewriting real story as TikTok narration...")
    prompt = f"""You are writing a short TikTok voiceover narrating a REAL cat rescue story.

The story was posted on Reddit by u/{story['author']} on r/rescuecats.
Rewrite it as a warm, emotional narration spoken directly to the viewer.

Rules:
- 8-12 sentences max
- Stay 100% true to the real facts, never invent details
- Focus on the HAPPY ENDING — the rescue, the transformation, the love
- Warm, uplifting, emotional tone — make viewers smile and feel hope
- End with an inspiring call to action (adopt, share love, support rescues)
- NO requests for money, donations, or financial help
- NO hashtags, emojis, or stage directions
- Write ONLY the spoken narration

Original title: {story['title']}
Original story: {story['body'][:2000]}
"""

    # Try Ollama first (local, for Colab)
    try:
        import ollama
        response = ollama.chat(
            model='qwen2.5-coder:7b',
            messages=[{'role': 'user', 'content': prompt}]
        )
        script = response['message']['content'].strip()
        logger.info(f"Script ready (Ollama) ({len(script)} chars)")
        return script
    except ImportError:
        logger.info("Ollama not available, trying HuggingFace...")
    except Exception as e:
        logger.warning(f"Ollama failed: {e}, trying HuggingFace...")

    # Try HuggingFace
    try:
        client = InferenceClient("meta-llama/Llama-3.2-1B-Instruct", token=api_key)
        response = client.chat_completion(
            messages=[{"role": "user", "content": prompt}],
            max_tokens=500
        )
        script = response.choices[0].message.content.strip()
        logger.info(f"Script ready (HuggingFace) ({len(script)} chars)")
        return script
    except Exception as e:
        logger.warning(f"HuggingFace failed: {e}, trying Groq...")
        try:
            response = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
                json={"model": "llama-3.3-70b-versatile", "messages": [{"role": "user", "content": prompt}]},
                timeout=30,
            )
            response.raise_for_status()
            script = response.json()["choices"][0]["message"]["content"].strip()
            logger.info(f"Script ready (Groq fallback) ({len(script)} chars)")
            return script
        except Exception as e2:
            raise TikTokAPIError(f"Failed to generate script: {e2}") from e2


def detect_cat_description(image_paths: list, api_key: str) -> str:
    if not image_paths:
        return "cat"
    try:
        import base64
        img_path = image_paths[0]
        img_data = base64.b64encode(img_path.read_bytes()).decode()
        ext = "jpeg" if str(img_path).endswith(".jpg") else "png"

        resp = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {api_key}"},
            json={
                "model": "meta-llama/llama-4-scout-17b-16e-instruct",
                "max_tokens": 50,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "image_url",
                         "image_url": {"url": f"data:image/{ext};base64,{img_data}"}},
                        {"type": "text",
                         "text": "Describe this cat in 3-5 words focusing only on color and markings. Examples: 'orange tabby cat', 'black and white cat', 'grey kitten', 'calico cat', 'brown tabby kitten'. Reply with ONLY the description, nothing else."}
                    ]
                }]
            },
            timeout=15,
        )
        resp.raise_for_status()
        description = resp.json()["choices"][0]["message"]["content"].strip().lower()
        description = description.split(".")[0].split(",")[0].strip()
        logger.info(f"Cat detected as: '{description}'")
        return description
    except Exception as e:
        logger.warning(f"Could not detect cat color: {e}, using generic search")
        return "rescue cat"


def load_tiktok_config() -> dict:
    config_path = Path(__file__).parent / "tiktok_config.json"
    if config_path.exists():
        return json.loads(config_path.read_text())
    return {}


def refresh_tiktok_token(config: dict) -> Optional[str]:
    logger.info("Refreshing TikTok access token...")
    resp = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "grant_type": "refresh_token",
            "refresh_token": config["refresh_token"],
            "client_key": config["client_key"],
            "client_secret": config["client_secret"],
        },
        timeout=30,
    )
    if resp.status_code != 200:
        logger.error(f"Token refresh failed: {resp.status_code} - {resp.text}")
        return None
    data = resp.json()
    new_token = data.get("access_token")
    if new_token:
        config["access_token"] = new_token
        if "refresh_token" in data:
            config["refresh_token"] = data["refresh_token"]
        config_path = Path(__file__).parent / "tiktok_config.json"
        config_path.write_text(json.dumps(config, indent=2))
        logger.info("Token refreshed and saved!")
    return new_token
