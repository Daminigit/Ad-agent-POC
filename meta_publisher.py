"""
Publish generated ads to Meta (Facebook + Instagram) via the Graph / Marketing API.

Three ways to publish:
  1. Facebook Page post   — organic video or photo post on your Page.
  2. Instagram post       — organic Reel / feed image / Story on your IG Business account.
  3. Paid Meta ad         — Campaign → Ad Set → Creative → Ad in your ad account.
                            Always created PAUSED, so nothing spends money until you
                            review and switch it on in Ads Manager.

Configuration (.env):
  META_ACCESS_TOKEN        System-user or long-lived user token with pages_manage_posts,
                           pages_read_engagement, instagram_basic, instagram_content_publish,
                           ads_management, business_management.
  META_PAGE_ID             Facebook Page ID.
  META_PAGE_ACCESS_TOKEN   Optional. Derived from META_ACCESS_TOKEN when not set.
  META_IG_USER_ID          Instagram Business/Creator account ID linked to the Page.
  META_AD_ACCOUNT_ID       Ad account ID (with or without the "act_" prefix).
  META_GRAPH_VERSION       Optional, default v23.0.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

DEFAULT_GRAPH_VERSION = "v23.0"

CTA_TYPES = ["LEARN_MORE", "BOOK_NOW", "CONTACT_US", "SIGN_UP", "GET_QUOTE", "CALL_NOW", "APPLY_NOW"]

# Objective → (ad set optimization goal, billing event, destination type)
OBJECTIVES: Dict[str, tuple] = {
    "OUTCOME_TRAFFIC": ("LINK_CLICKS", "IMPRESSIONS", "WEBSITE"),
    "OUTCOME_AWARENESS": ("REACH", "IMPRESSIONS", None),
    "OUTCOME_ENGAGEMENT": ("THRUPLAY", "IMPRESSIONS", None),
}


class MetaPublishError(RuntimeError):
    """Raised when the Graph API rejects a request."""


@dataclass
class MetaConfig:
    access_token: str = ""
    page_id: str = ""
    page_access_token: str = ""
    ig_user_id: str = ""
    ad_account_id: str = ""
    graph_version: str = DEFAULT_GRAPH_VERSION

    @classmethod
    def from_env(cls) -> "MetaConfig":
        acct = os.getenv("META_AD_ACCOUNT_ID", "").strip()
        if acct in ("act_", "act"):  # placeholder from .env.example
            acct = ""
        if acct and not acct.startswith("act_"):
            acct = f"act_{acct}"
        return cls(
            access_token=os.getenv("META_ACCESS_TOKEN", "").strip(),
            page_id=os.getenv("META_PAGE_ID", "").strip(),
            page_access_token=os.getenv("META_PAGE_ACCESS_TOKEN", "").strip(),
            ig_user_id=os.getenv("META_IG_USER_ID", "").strip(),
            ad_account_id=acct,
            graph_version=os.getenv("META_GRAPH_VERSION", DEFAULT_GRAPH_VERSION).strip() or DEFAULT_GRAPH_VERSION,
        )

    @property
    def can_post_facebook(self) -> bool:
        return bool(self.page_id and (self.page_access_token or self.access_token))

    @property
    def can_post_instagram(self) -> bool:
        return bool(self.ig_user_id and self.access_token and self.page_id)

    @property
    def can_run_ads(self) -> bool:
        return bool(self.ad_account_id and self.access_token and self.page_id)

    def missing_for(self, target: str) -> List[str]:
        need = {
            "facebook": ["META_PAGE_ID", "META_ACCESS_TOKEN"],
            "instagram": ["META_IG_USER_ID", "META_PAGE_ID", "META_ACCESS_TOKEN"],
            "ads": ["META_AD_ACCOUNT_ID", "META_PAGE_ID", "META_ACCESS_TOKEN"],
        }[target]
        values = {
            "META_PAGE_ID": self.page_id,
            "META_ACCESS_TOKEN": self.access_token or (self.page_access_token if target == "facebook" else ""),
            "META_IG_USER_ID": self.ig_user_id,
            "META_AD_ACCOUNT_ID": self.ad_account_id,
        }
        return [k for k in need if not values[k]]


@dataclass
class AdTargeting:
    countries: List[str] = field(default_factory=lambda: ["IN"])
    cities: List[Dict[str, Any]] = field(default_factory=list)  # [{"key": "1035921", "radius": 25, "distance_unit": "kilometer"}]
    age_min: int = 25
    age_max: int = 65
    housing_category: bool = True  # Meta's "Housing" special ad category for real-estate ads

    def to_api(self) -> Dict[str, Any]:
        geo: Dict[str, Any] = {}
        if self.cities:
            geo["cities"] = self.cities
        else:
            geo["countries"] = self.countries
        t: Dict[str, Any] = {
            "geo_locations": geo,
            # Housing ads may not narrow by age; Meta requires 18–65+.
            "age_min": 18 if self.housing_category else self.age_min,
            "age_max": 65 if self.housing_category else self.age_max,
            "targeting_automation": {"advantage_audience": 0},
        }
        return t


@dataclass
class PublishResult:
    target: str
    ok: bool
    ids: Dict[str, str] = field(default_factory=dict)
    url: str = ""
    message: str = ""
    dry_run: bool = False
    requests: List[Dict[str, Any]] = field(default_factory=list)


class MetaPublisher:
    def __init__(
        self,
        config: Optional[MetaConfig] = None,
        dry_run: bool = False,
        log: Optional[Callable[[str], None]] = None,
        timeout: int = 300,
    ):
        self.cfg = config or MetaConfig.from_env()
        self.dry_run = dry_run
        self.log = log or (lambda _m: None)
        self.timeout = timeout
        self._requests: List[Dict[str, Any]] = []

    # ───────────────────────── HTTP helpers ─────────────────────────

    def _url(self, path: str, video: bool = False) -> str:
        host = "graph-video.facebook.com" if video else "graph.facebook.com"
        return f"https://{host}/{self.cfg.graph_version}/{path.lstrip('/')}"

    def _call(
        self,
        method: str,
        path: str,
        token: str,
        data: Optional[Dict[str, Any]] = None,
        files: Optional[Dict[str, Any]] = None,
        video: bool = False,
        fake: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        payload = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in (data or {}).items() if v is not None}
        self._requests.append({
            "method": method,
            "path": path,
            "data": {k: v for k, v in payload.items()},
            "files": list((files or {}).keys()),
        })
        if self.dry_run:
            return fake or {"id": f"dryrun_{len(self._requests)}"}

        payload["access_token"] = token
        url = self._url(path, video=video)
        if method == "GET":
            resp = requests.get(url, params=payload, timeout=self.timeout)
        else:
            resp = requests.post(url, data=payload, files=files, timeout=self.timeout)
        try:
            body = resp.json()
        except ValueError:
            raise MetaPublishError(f"{method} {path}: HTTP {resp.status_code} {resp.text[:300]}")
        if resp.status_code >= 400 or "error" in body:
            err = body.get("error", {})
            msg = err.get("error_user_msg") or err.get("message") or resp.text[:300]
            raise MetaPublishError(f"{method} {path}: {msg} (code {err.get('code')}, subcode {err.get('error_subcode')})")
        return body

    def _page_token(self) -> str:
        if self.cfg.page_access_token:
            return self.cfg.page_access_token
        if self.dry_run:
            return "dry_run_page_token"
        body = self._call("GET", self.cfg.page_id, self.cfg.access_token, {"fields": "access_token"})
        tok = body.get("access_token")
        if not tok:
            raise MetaPublishError(
                "Could not get a Page access token. Make sure META_ACCESS_TOKEN belongs to a user/system user "
                "with a role on the Page, or set META_PAGE_ACCESS_TOKEN."
            )
        self.cfg.page_access_token = tok
        return tok

    def _result(self, target: str, ids: Dict[str, str], url: str = "", message: str = "") -> PublishResult:
        res = PublishResult(target=target, ok=True, ids=ids, url=url, message=message,
                            dry_run=self.dry_run, requests=list(self._requests))
        self._requests.clear()
        return res

    # ───────────────────────── Facebook Page ─────────────────────────

    def post_to_facebook(self, media_path: Path, caption: str, title: str = "") -> PublishResult:
        media_path = Path(media_path)
        token = self._page_token()
        is_video = media_path.suffix.lower() in {".mp4", ".mov", ".m4v"}
        with open(media_path, "rb") as fh:
            if is_video:
                self.log("Uploading video to Facebook Page…")
                body = self._call(
                    "POST", f"{self.cfg.page_id}/videos", token,
                    data={"description": caption, "title": title or None},
                    files={"source": (media_path.name, fh, "video/mp4")},
                    video=True,
                )
                vid = body["id"]
                return self._result("facebook", {"video_id": vid}, url=f"https://www.facebook.com/{vid}",
                                    message="Video posted to your Facebook Page (may take a minute to finish processing).")
            self.log("Uploading photo to Facebook Page…")
            body = self._call(
                "POST", f"{self.cfg.page_id}/photos", token,
                data={"message": caption},
                files={"source": (media_path.name, fh, "image/png")},
            )
        post_id = body.get("post_id") or body["id"]
        return self._result("facebook", {"photo_id": body["id"], "post_id": post_id},
                            url=f"https://www.facebook.com/{post_id}", message="Photo posted to your Facebook Page.")

    # ───────────────────────── Instagram ─────────────────────────

    def _hosted_image_url(self, image_path: Path) -> str:
        """IG fetches images by URL. Host the file as an unpublished Page photo and use its CDN URL."""
        token = self._page_token()
        with open(image_path, "rb") as fh:
            body = self._call(
                "POST", f"{self.cfg.page_id}/photos", token,
                data={"published": "false"},
                files={"source": (image_path.name, fh, "image/png")},
            )
        info = self._call("GET", body["id"], token, {"fields": "images"},
                          fake={"images": [{"source": "https://example.com/dry-run.png", "width": 1080}]})
        images = sorted(info.get("images", []), key=lambda i: i.get("width", 0), reverse=True)
        if not images:
            raise MetaPublishError("Facebook did not return a hosted URL for the image.")
        return images[0]["source"]

    def _wait_ig_container(self, container_id: str, max_wait: int = 600) -> None:
        if self.dry_run:
            return
        deadline = time.time() + max_wait
        while time.time() < deadline:
            body = self._call("GET", container_id, self.cfg.access_token, {"fields": "status_code,status"})
            code = body.get("status_code")
            if code == "FINISHED":
                return
            if code in {"ERROR", "EXPIRED"}:
                raise MetaPublishError(f"Instagram could not process the media: {body.get('status')}")
            self.log(f"Instagram is processing the media ({code})…")
            time.sleep(5)
        raise MetaPublishError("Timed out waiting for Instagram to process the media.")

    def post_to_instagram(self, media_path: Path, caption: str, as_story: bool = False) -> PublishResult:
        media_path = Path(media_path)
        token = self.cfg.access_token
        ig = self.cfg.ig_user_id
        is_video = media_path.suffix.lower() in {".mp4", ".mov", ".m4v"}

        if is_video:
            self.log("Creating Instagram upload session…")
            body = self._call(
                "POST", f"{ig}/media", token,
                data={
                    "media_type": "STORIES" if as_story else "REELS",
                    "upload_type": "resumable",
                    "caption": None if as_story else caption,
                    "share_to_feed": None if as_story else "true",
                },
                fake={"id": "dryrun_container", "uri": "https://rupload.facebook.com/dry-run"},
            )
            container = body["id"]
            upload_uri = body.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{self.cfg.graph_version}/{container}"
            size = media_path.stat().st_size
            self.log(f"Uploading {size / 1e6:.1f} MB video to Instagram…")
            self._requests.append({"method": "POST", "path": upload_uri, "data": {"file_size": size}, "files": ["video"]})
            if not self.dry_run:
                with open(media_path, "rb") as fh:
                    r = requests.post(
                        upload_uri,
                        headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)},
                        data=fh,
                        timeout=self.timeout,
                    )
                if r.status_code >= 400:
                    raise MetaPublishError(f"Instagram video upload failed: HTTP {r.status_code} {r.text[:300]}")
        else:
            self.log("Hosting image for Instagram…")
            image_url = self._hosted_image_url(media_path)
            body = self._call(
                "POST", f"{ig}/media", token,
                data={
                    "image_url": image_url,
                    "media_type": "STORIES" if as_story else None,
                    "caption": None if as_story else caption,
                },
            )
            container = body["id"]

        self._wait_ig_container(container)
        self.log("Publishing on Instagram…")
        pub = self._call("POST", f"{ig}/media_publish", token, {"creation_id": container})
        media_id = pub["id"]
        permalink = ""
        if not self.dry_run:
            try:
                permalink = self._call("GET", media_id, token, {"fields": "permalink"}).get("permalink", "")
            except MetaPublishError:
                pass
        kind = "Story" if as_story else ("Reel" if is_video else "post")
        return self._result("instagram", {"container_id": container, "media_id": media_id},
                            url=permalink, message=f"Instagram {kind} published.")

    # ───────────────────────── Paid ads (Marketing API) ─────────────────────────

    def _upload_ad_image(self, image_path: Path) -> str:
        with open(image_path, "rb") as fh:
            body = self._call(
                "POST", f"{self.cfg.ad_account_id}/adimages", self.cfg.access_token,
                files={"filename": (image_path.name, fh, "image/png")},
                fake={"images": {image_path.name: {"hash": "dryrun_hash"}}},
            )
        images = body.get("images", {})
        if not images:
            raise MetaPublishError("Ad image upload returned no hash.")
        return next(iter(images.values()))["hash"]

    def _video_thumbnail(self, video_path: Path) -> Path:
        out = Path(tempfile.mkdtemp()) / f"{video_path.stem}_thumb.jpg"
        subprocess.run(
            ["ffmpeg", "-y", "-ss", "1.5", "-i", str(video_path), "-frames:v", "1", "-q:v", "2", str(out)],
            check=True, capture_output=True,
        )
        return out

    def _wait_ad_video(self, video_id: str, max_wait: int = 600) -> None:
        if self.dry_run:
            return
        deadline = time.time() + max_wait
        while time.time() < deadline:
            body = self._call("GET", video_id, self.cfg.access_token, {"fields": "status"})
            status = (body.get("status") or {}).get("video_status")
            if status == "ready":
                return
            if status == "error":
                raise MetaPublishError(f"Meta could not process the ad video: {body.get('status')}")
            self.log(f"Meta is processing the ad video ({status})…")
            time.sleep(5)
        raise MetaPublishError("Timed out waiting for the ad video to process.")

    def create_paid_ad(
        self,
        media_path: Path,
        name: str,
        primary_text: str,
        headline: str,
        link_url: str,
        daily_budget: float,
        targeting: AdTargeting,
        objective: str = "OUTCOME_TRAFFIC",
        cta: str = "LEARN_MORE",
        days: int = 7,
        include_instagram: bool = True,
    ) -> PublishResult:
        """Create campaign → ad set → creative → ad, all PAUSED. daily_budget is in the
        ad account's currency (e.g. ₹500.00); Meta takes it in minor units."""
        media_path = Path(media_path)
        token = self.cfg.access_token
        acct = self.cfg.ad_account_id
        is_video = media_path.suffix.lower() in {".mp4", ".mov", ".m4v"}
        opt_goal, billing, destination = OBJECTIVES[objective]
        if is_video is False and opt_goal == "THRUPLAY":
            opt_goal = "POST_ENGAGEMENT"

        # 1. Media
        if is_video:
            self.log("Uploading video to the ad account…")
            with open(media_path, "rb") as fh:
                vid = self._call(
                    "POST", f"{acct}/advideos", token,
                    data={"name": media_path.name},
                    files={"source": (media_path.name, fh, "video/mp4")},
                    video=True,
                )["id"]
            self.log("Extracting a thumbnail frame…")
            thumb_hash = self._upload_ad_image(self._video_thumbnail(media_path)) if not self.dry_run else "dryrun_hash"
            self._wait_ad_video(vid)
        else:
            self.log("Uploading image to the ad account…")
            img_hash = self._upload_ad_image(media_path)

        # 2. Campaign
        self.log("Creating campaign (paused)…")
        special = ["HOUSING"] if targeting.housing_category else []
        camp = self._call("POST", f"{acct}/campaigns", token, {
            "name": f"{name} — Campaign",
            "objective": objective,
            "status": "PAUSED",
            "special_ad_categories": special,
            "special_ad_category_country": targeting.countries if special else None,
            "is_adset_budget_sharing_enabled": "false",
        })["id"]

        # 3. Ad set
        self.log("Creating ad set (paused)…")
        start = int(time.time()) + 3600
        adset_data = {
            "name": f"{name} — Ad Set",
            "campaign_id": camp,
            "daily_budget": int(round(daily_budget * 100)),
            "billing_event": billing,
            "optimization_goal": opt_goal,
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
            "targeting": targeting.to_api(),
            "start_time": start,
            "end_time": start + days * 86400,
            "status": "PAUSED",
            "destination_type": destination,
        }
        if not include_instagram:
            adset_data["targeting"]["publisher_platforms"] = ["facebook"]
        adset = self._call("POST", f"{acct}/adsets", token, adset_data)["id"]

        # 4. Creative
        self.log("Creating ad creative…")
        cta_obj = {"type": cta, "value": {"link": link_url}}
        story: Dict[str, Any] = {"page_id": self.cfg.page_id}
        if include_instagram and self.cfg.ig_user_id:
            story["instagram_user_id"] = self.cfg.ig_user_id
        if is_video:
            story["video_data"] = {
                "video_id": vid,
                "image_hash": thumb_hash,
                "title": headline,
                "message": primary_text,
                "call_to_action": cta_obj,
            }
        else:
            story["link_data"] = {
                "image_hash": img_hash,
                "link": link_url,
                "message": primary_text,
                "name": headline,
                "call_to_action": cta_obj,
            }
        creative = self._call("POST", f"{acct}/adcreatives", token, {
            "name": f"{name} — Creative",
            "object_story_spec": story,
        })["id"]

        # 5. Ad
        self.log("Creating ad (paused)…")
        ad = self._call("POST", f"{acct}/ads", token, {
            "name": f"{name} — Ad",
            "adset_id": adset,
            "creative": {"creative_id": creative},
            "status": "PAUSED",
        })["id"]

        acct_num = acct.replace("act_", "")
        url = f"https://adsmanager.facebook.com/adsmanager/manage/ads?act={acct_num}&selected_ad_ids={ad}"
        ids = {"campaign_id": camp, "adset_id": adset, "creative_id": creative, "ad_id": ad}
        ids["video_id" if is_video else "image_hash"] = vid if is_video else img_hash
        return self._result("ads", ids, url=url,
                            message="Ad created PAUSED. Review it in Ads Manager and switch it on when ready.")

    # ───────────────────────── Manage existing campaigns ─────────────────────────

    def account_currency(self) -> str:
        body = self._call("GET", self.cfg.ad_account_id, self.cfg.access_token,
                          {"fields": "currency"}, fake={"currency": "INR"})
        self._requests.clear()
        return body.get("currency", "")

    def list_campaigns(self, limit: int = 25) -> List[Dict[str, Any]]:
        """Campaigns in the ad account with their ad sets, ads and lifetime results."""
        fields = (
            "id,name,objective,status,effective_status,created_time,"
            "insights.date_preset(maximum){spend,impressions,clicks,reach},"
            "adsets.limit(25){id,name,status,effective_status,daily_budget,lifetime_budget,start_time,end_time,"
            "ads.limit(25){id,name,status,effective_status}}"
        )
        fake = {"data": [{
            "id": "dryrun_campaign", "name": "Aurelia Heights Diwali — Campaign", "objective": "OUTCOME_TRAFFIC",
            "status": "PAUSED", "effective_status": "PAUSED", "created_time": "2026-11-21T10:00:00+0530",
            "insights": {"data": [{"spend": "0", "impressions": "0", "clicks": "0", "reach": "0"}]},
            "adsets": {"data": [{
                "id": "dryrun_adset", "name": "Aurelia Heights Diwali — Ad Set", "status": "PAUSED",
                "effective_status": "PAUSED", "daily_budget": "50000",
                "start_time": "2026-11-21T11:00:00+0530", "end_time": "2026-11-28T11:00:00+0530",
                "ads": {"data": [{"id": "dryrun_ad", "name": "Aurelia Heights Diwali — Ad",
                                  "status": "PAUSED", "effective_status": "PAUSED"}]},
            }]},
        }]}
        body = self._call("GET", f"{self.cfg.ad_account_id}/campaigns", self.cfg.access_token,
                          {"fields": fields, "limit": limit,
                           "filtering": [{"field": "effective_status", "operator": "NOT_IN",
                                          "value": ["DELETED", "ARCHIVED"]}]},
                          fake=fake)
        self._requests.clear()
        return body.get("data", [])

    def _update(self, object_id: str, data: Dict[str, Any], what: str) -> PublishResult:
        self._call("POST", object_id, self.cfg.access_token, data, fake={"success": True})
        return self._result("edit", {"id": object_id}, message=what)

    def set_status(self, object_id: str, status: str) -> PublishResult:
        """status: ACTIVE, PAUSED or ARCHIVED."""
        if status not in {"ACTIVE", "PAUSED", "ARCHIVED"}:
            raise ValueError(f"Unsupported status {status}")
        return self._update(object_id, {"status": status}, f"Status set to {status}.")

    def activate_campaign(self, campaign: Dict[str, Any]) -> PublishResult:
        """Switch on the campaign and every ad set and ad under it (all three must be ACTIVE to deliver)."""
        for adset in (campaign.get("adsets") or {}).get("data", []):
            for ad in (adset.get("ads") or {}).get("data", []):
                self._call("POST", ad["id"], self.cfg.access_token, {"status": "ACTIVE"}, fake={"success": True})
            self._call("POST", adset["id"], self.cfg.access_token, {"status": "ACTIVE"}, fake={"success": True})
        self._call("POST", campaign["id"], self.cfg.access_token, {"status": "ACTIVE"}, fake={"success": True})
        return self._result("edit", {"id": campaign["id"]},
                            message="Campaign switched on. Meta reviews the ad before it starts delivering.")

    def update_adset(
        self,
        adset_id: str,
        daily_budget: Optional[float] = None,
        end_time: Optional[int] = None,
        name: Optional[str] = None,
    ) -> PublishResult:
        """daily_budget in account currency (converted to minor units); end_time as a unix timestamp."""
        data: Dict[str, Any] = {}
        if daily_budget is not None:
            data["daily_budget"] = int(round(daily_budget * 100))
        if end_time is not None:
            data["end_time"] = int(end_time)
        if name:
            data["name"] = name
        if not data:
            raise ValueError("Nothing to update.")
        return self._update(adset_id, data, "Ad set updated.")

    def rename(self, object_id: str, name: str) -> PublishResult:
        return self._update(object_id, {"name": name}, "Renamed.")


def default_caption(project: Any, festival: str = "") -> str:
    """Build a fact-based caption from the project data (RERA number always included)."""
    lines = []
    fest = festival if festival and festival not in {"None", "Family"} else ""
    head = getattr(project, "name", "") or getattr(project, "marketing_name", "")
    city = getattr(project, "city", "")
    lines.append(f"{'This ' + fest + ', ' if fest else ''}discover {head}{' in ' + city if city else ''}.")
    units = getattr(project, "available_units", None) or []
    if units:
        lines.append("Homes: " + ", ".join(units[:4]))
    price = getattr(project, "lowest_price_inr", None)
    if price:
        lines.append(f"Starting ₹{price / 1e5:.0f} Lakh*" if price < 1e7 else f"Starting ₹{price / 1e7:.2f} Cr*")
    phone = getattr(project, "marketing_phone", "")
    if phone:
        lines.append(f"Call {phone} to book a site visit.")
    rera = getattr(project, "rera_number", "")
    if rera:
        lines.append(f"RERA No: {rera}")
    if price:
        lines.append("*Prices exclude registration, stamp duty and other charges.")
    return "\n".join(lines)
