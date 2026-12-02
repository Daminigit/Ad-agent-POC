"""
Festive Real-Estate Studio — Streamlit Web Application
======================================================
Single-upload studio: Converts property renders, project details JSON, and branding
into compliant 4K video ads (Gemini Veo 3.1) and RERA-verified social posters (Pillow).
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

import streamlit as st
from PIL import Image
from dotenv import load_dotenv

# Ensure root workspace is preferred on sys.path
_root_dir = str(Path(__file__).resolve().parent)
if _root_dir not in sys.path:
    sys.path.insert(0, _root_dir)

from project_data import (
    ProjectData,
    RenderInfo,
    filter_approved_renders,
    parse_project_json,
)
from planner import AdPlan, fmt_seconds, plan_all_versions, plan_video_ad, plan_with_agent, validate_plan
from veo_client import VeoClient
from music import build_music_track
from endcard import create_endcard_clip, render_endcard_image
from overlays import DEFAULT_MUSIC_LEVEL, assemble_final_video, audio_mix_filter
from script_writer import generate_script_options, ScriptOption, get_script_timing_profile
from voiceover import generate_indian_voiceover, voice_window_seconds
from meta_publish_ui import render_meta_campaign_manager, render_meta_publish_panel, render_meta_sidebar_status

try:
    from poster_generator.layout_templates import render_poster_with_template, TEMPLATES
    from poster_generator.config import SIZES as POSTER_SIZES, IMAGE_PRICE_USD
    from poster_generator.headlines import generate_headlines
    from poster_generator.background import generate_festive_background, build_background_prompt
except ImportError:
    from layout_templates import render_poster_with_template, TEMPLATES
    from config import SIZES as POSTER_SIZES, IMAGE_PRICE_USD
    from headlines import generate_headlines
    from background import generate_festive_background, build_background_prompt

load_dotenv()

# Page Configuration
st.set_page_config(
    page_title="Real-Estate Studio | Video Ads & Festive Posters",
    page_icon="🎬",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom Styling (Dark mode, glassmorphism, gold accents)
st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&family=Playfair+Display:wght@600;700&display=swap');
    
    html, body, [class*="css"] {
        font-family: 'Plus Jakarta Sans', sans-serif;
    }
    
    .stApp {
        background: radial-gradient(circle at 10% 20%, #0d1117 0%, #080a0e 100%);
        color: #f0f3f6;
    }
    
    .hero-container {
        padding: 1.8rem 2.2rem;
        background: linear-gradient(135deg, rgba(31, 42, 68, 0.45) 0%, rgba(13, 17, 23, 0.7) 100%);
        border: 1px solid rgba(212, 175, 55, 0.3);
        border-radius: 16px;
        margin-bottom: 2rem;
        box-shadow: 0 10px 30px rgba(0, 0, 0, 0.4);
    }
    
    .gold-text {
        color: #D4AF37;
        font-weight: 700;
        font-family: 'Playfair Display', serif;
    }
    
    .card-box {
        background: rgba(18, 24, 38, 0.65);
        border: 1px solid rgba(255, 255, 255, 0.08);
        border-radius: 12px;
        padding: 1.2rem;
        margin-bottom: 1rem;
    }
    
    .status-badge {
        padding: 4px 10px;
        border-radius: 8px;
        font-size: 0.82rem;
        font-weight: 600;
        display: inline-block;
    }
    .status-verified {
        background: rgba(16, 185, 129, 0.2);
        color: #10B981;
        border: 1px solid #10B981;
    }
    .status-draft {
        background: rgba(245, 158, 11, 0.2);
        color: #F59E0B;
        border: 1px solid #F59E0B;
    }
</style>
""", unsafe_allow_html=True)


# ─────────────────────────────────────────────
# Sidebar: Setup & API Config
# ─────────────────────────────────────────────

with st.sidebar:
    st.markdown("### ⚙️ Engine Status")
    backend_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    has_api_key = bool(backend_key and not backend_key.startswith("your_"))

    if has_api_key:
        st.markdown(
            """
            <div style="background: rgba(34, 197, 94, 0.12); border: 1px solid rgba(34, 197, 94, 0.4); border-radius: 8px; padding: 10px 14px; margin-bottom: 12px;">
                <span style="color: #22c55e; font-weight: 600; font-size: 14px;">🟢 Gemini AI Connected</span>
                <div style="font-size: 11px; color: #a1a1aa; margin-top: 4px;">Loaded securely from backend .env</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            """
            <div style="background: rgba(234, 179, 8, 0.12); border: 1px solid rgba(234, 179, 8, 0.4); border-radius: 8px; padding: 10px 14px; margin-bottom: 12px;">
                <span style="color: #eab308; font-weight: 600; font-size: 14px;">⚪ Demo / Simulation Mode</span>
                <div style="font-size: 11px; color: #a1a1aa; margin-top: 4px;">No API key in .env (₹0 cost local previews)</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    enable_simulation = st.checkbox(
        "🧪 Simulation / Dry-Run Mode",
        value=(not has_api_key),
        help="Generates test assembly locally using FFmpeg motion zooms (0 cost).",
    )

    use_scene_agent = st.checkbox(
        "🤖 Plan scenes with Gemini agent",
        value=False,
        help="Sends the scene-planner system prompt to Gemini. Its plan is checked against the rules; "
             "if it breaks any rule the built-in rule engine is used instead.",
    )

    st.divider()
    render_meta_sidebar_status()

    st.divider()
    st.markdown("### 📖 About Unified Studio")
    st.caption(
        "Upload your project factsheet, brand logo, and architectural renders once. "
        "Seamlessly switch between generating broadcast-ready 4K video ads and "
        "high-resolution RERA-compliant social media posters with zero re-uploading."
    )


# ─────────────────────────────────────────────
# Header Hero Banner
# ─────────────────────────────────────────────

st.markdown("""
<div class="hero-container">
    <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
        <h1 style="margin: 0; font-size: 2.2rem;">✨ Real-Estate Ad & Poster Studio</h1>
        <span class="status-badge" style="background: rgba(212, 175, 55, 0.2); color: #D4AF37; border: 1px solid #D4AF37;">
            Unified Studio: Video Ads + Social Posters
        </span>
    </div>
    <p style="margin: 0.6rem 0 0 0; color: #cbd5e1; font-size: 1.02rem; line-height: 1.5;">
        Single Input Studio: Upload your project details once. Generate both <strong>Veo 3.1 Video Ads</strong> and <strong>RERA-Compliant Social Posters</strong>.
    </p>
</div>
""", unsafe_allow_html=True)


# ─────────────────────────────────────────────
# Section 1: Campaign Celebration Theme
# ─────────────────────────────────────────────

st.markdown("### 🎨 1. Campaign Celebration Theme")
template_choice = st.radio(
    "Ad Template",
    options=["🪔 Indian Festival Ad", "🏢 Standard Luxury Ad", "👨‍👩‍👧‍👦 Family Living & Community Ad"],
    index=0,
    horizontal=True,
    help="Select 'Indian Festival' for cultural celebrations like Diwali, 'Standard' for modern architectural luxury, or 'Family Living' for wholesome community lifestyle.",
    label_visibility="collapsed",
    key="campaign_template_choice",
)

is_festival_template = "Indian Festival" in template_choice
is_family_template = "Family Living" in template_choice

if is_festival_template:
    festival_list = [
        "Diwali", "Ugadi", "Dussehra", "Ganesh Chaturthi", "Onam",
        "Pongal/Sankranti", "Christmas", "Eid", "New Year"
    ]
    selected_festival = st.selectbox(
        "🎉 Festival Celebration Theme",
        options=festival_list,
        index=0,
        help="Select the festival to tailor visual decor, music, and headline copy.",
    )
elif is_family_template:
    selected_festival = "Family"
    st.info("👨‍👩‍👧‍👦 **Family Living Theme Active:** Heartwarming family lifestyle, vibrant green parks, kids play zones, safe community living, and multi-generational comfort.")
else:
    selected_festival = "None"
    st.info("🏢 **Standard Luxury Active:** Clean architectural drone shots, luxury ambient score, executive typography, and pricing highlights without festival decor.")


# ─────────────────────────────────────────────
# Section 2: Upload Assets & Project Data (Shared by Both)
# ─────────────────────────────────────────────

st.divider()
st.markdown("### 📁 2. Upload Project Assets & Configuration")
st.caption("Upload once — both the Video Ad Generator and Poster Generator will share these assets automatically.")

tab_upload, tab_sample = st.tabs(["📤 Upload Your Own Project", "⚡ Quick Sample Demo (Aurelia Heights)"])

uploaded_project_file = None
uploaded_logo_file = None
uploaded_render_files = []
uploaded_music_file = None

with tab_upload:
    u_col1, u_col2 = st.columns([1, 1], gap="medium")
    with u_col1:
        uploaded_project_file = st.file_uploader(
            "Upload Project Details JSON (Required)",
            type=["json"],
            help="Must contain project.name or project_name, rera.number, units, etc.",
        )
        uploaded_logo_file = st.file_uploader(
            "Upload Brand Logo PNG (Required)",
            type=["png", "jpg", "jpeg", "webp"],
            help="High-res transparent PNG recommended.",
        )
        uploaded_music_file = st.file_uploader(
            "Optional: Upload Custom Music Audio Track (MP3 / WAV)",
            type=["mp3", "wav", "m4a"],
            help="If omitted, a custom Indian festive instrumental will be generated for the video.",
        )

    with u_col2:
        uploaded_render_files = st.file_uploader(
            "Upload Property Render Images (Exterior / Interior / Amenity)",
            type=["png", "jpg", "jpeg", "webp"],
            accept_multiple_files=True,
            help="Upload architectural renders to be animated with image-to-video and used for posters.",
        )

with tab_sample:
    st.info("💡 You can quickly test using the pre-configured Aurelia Heights sample project files.")
    use_sample = st.button("Load Aurelia Heights Sample Assets", type="secondary")
    if use_sample:
        st.session_state["use_sample"] = True
        st.rerun()

# Determine active files (Uploaded vs Sample)
temp_workspace = Path(tempfile.gettempdir()) / "ad_generator_web_temp"
temp_workspace.mkdir(parents=True, exist_ok=True)

project_data_obj: Optional[ProjectData] = None
active_logo_path: Optional[str] = None
active_renders: List[RenderInfo] = []
active_music_path: Optional[str] = None

# If user clicked sample or has no uploads, offer sample fallback
if st.session_state.get("use_sample", False) or (not uploaded_project_file and Path("inputs/project.json").exists()):
    sample_proj_path = Path("inputs/project.json")
    if sample_proj_path.exists():
        try:
            project_data_obj = parse_project_json(sample_proj_path)
            sample_logo = Path("inputs/logo.png")
            if sample_logo.exists():
                active_logo_path = str(sample_logo)

            sample_renders_dir = Path("inputs/renders")
            if sample_renders_dir.exists():
                from main import load_renders_from_dir
                active_renders = load_renders_from_dir(sample_renders_dir)
        except Exception as e:
            st.error(f"Sample loading error: {e}")

# Process custom uploads if provided
if uploaded_project_file:
    try:
        p_temp = temp_workspace / uploaded_project_file.name
        p_temp.write_bytes(uploaded_project_file.getvalue())
        project_data_obj = parse_project_json(p_temp)
    except Exception as exc:
        st.error(f"❌ Project JSON Error: {exc}")
        project_data_obj = None

if uploaded_logo_file:
    l_temp = temp_workspace / uploaded_logo_file.name
    l_temp.write_bytes(uploaded_logo_file.getvalue())
    active_logo_path = str(l_temp)
    st.image(str(l_temp), caption="✅ Logo uploaded – applied across video ad endcard and poster header", width=200)

if uploaded_music_file:
    m_temp = temp_workspace / uploaded_music_file.name
    m_temp.write_bytes(uploaded_music_file.getvalue())
    active_music_path = str(m_temp)

# Render upload annotations UI
if uploaded_render_files:
    active_renders = []
    st.markdown("#### 🖼️ Configure Uploaded Renders")
    st.caption("Categorize and approve renders for video and poster creation:")
    r_cols = st.columns(min(len(uploaded_render_files), 3))

    for idx, r_file in enumerate(uploaded_render_files):
        r_dest = temp_workspace / r_file.name
        r_dest.write_bytes(r_file.getvalue())
        with r_cols[idx % 3]:
            try:
                img_prev = Image.open(r_dest)
                st.image(img_prev, caption=r_file.name, use_container_width=True)
            except Exception:
                st.write(r_file.name)

            r_type = st.selectbox(
                f"Type: {r_file.name[:18]}",
                options=["exterior", "interior", "amenity"],
                index=0 if "exterior" in r_file.name.lower() or idx == 0 else 1,
                key=f"rtype_{idx}",
            )
            is_approved = st.checkbox("Approved for ads & posters", value=True, key=f"appr_{idx}")
            r_desc = st.text_input("What it shows", value="", key=f"rdesc_{idx}",
                                   placeholder="e.g. twin towers at dusk")
            r_focus = st.selectbox(
                "Vertical 9:16 crop focus",
                options=["center", "left", "right"],
                index=0,
                key=f"rfocus_{idx}",
                help="Focus area when cropped for vertical 9:16 video ads and Instagram Stories.",
            )

            active_renders.append(RenderInfo(
                filepath=str(r_dest),
                render_type=r_type,
                approved=is_approved,
                description=r_desc,
                focus=r_focus,
            ))


# ─────────────────────────────────────────────
# Section 3: Project Summary Display
# ─────────────────────────────────────────────

if project_data_obj:
    st.divider()
    status_class = "status-verified" if project_data_obj.is_verified else "status-draft"
    status_label = "VERIFIED PROJECT" if project_data_obj.is_verified else "UNVERIFIED PROJECT"

    st.markdown(f"""
    <div class="card-box">
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.5rem;">
            <h3 style="margin: 0;" class="gold-text">{project_data_obj.name}</h3>
            <span class="status-badge {status_class}">{status_label}</span>
        </div>
        <div style="color: #cbd5e1; font-size: 0.95rem; line-height: 1.6;">
            <strong>Promoter:</strong> {project_data_obj.promoter} &nbsp;|&nbsp;
            <strong>Location:</strong> {project_data_obj.marketing_name}, {project_data_obj.city} &nbsp;|&nbsp;
            <strong>RERA No:</strong> <code style="color: #10B981;">{project_data_obj.rera_number}</code>
            <br>
            <strong>Configurations:</strong> {project_data_obj.formatted_units_summary} from <strong>{project_data_obj.formatted_lowest_price}</strong>
        </div>
    </div>
    """, unsafe_allow_html=True)


# ─────────────────────────────────────────────
# Section 4: 🚀 Choose Generation Studio (Tabs)
# ─────────────────────────────────────────────

if project_data_obj:
    effective_key = backend_key if has_api_key else ""
    st.divider()
    st.markdown("### 🚀 3. Generation Studio")

    tab_video, tab_poster = st.tabs([
        "🎬 1. Video Ad Generator (Veo 3.1 Fast)",
        "🎨 2. Festive Poster Generator (Social Media & Print)",
    ])

    # ═════════════════════════════════════════════════════════════════
    # STUDIO TAB 1: VIDEO AD GENERATOR
    # ═════════════════════════════════════════════════════════════════
    with tab_video:
        st.markdown("#### 🎬 Video Ad Specifications & Formats")

        col_cfg1, col_cfg2 = st.columns([1, 1], gap="medium")
        with col_cfg1:
            video_length = st.number_input(
                "⏱️ Video Length (seconds)",
                min_value=10,
                max_value=60,
                value=10,
                step=1,
                help="Allowed 10–60 seconds. Default: 10 seconds (~₹62 at 720p).",
                key="v_length_input",
            )
            make_all_versions = st.checkbox(
                "🎞️ Make all three versions (60 s, 20 s, 10 s)",
                value=False,
                help="Plans the 60 s video first and cuts the 20 s and 10 s versions from the same clips, so Veo is paid for only once.",
                key="v_make_all_versions",
            )
        with col_cfg2:
            col_sub1, col_sub2 = st.columns(2)
            with col_sub1:
                aspect_ratio = st.selectbox(
                    "📐 Aspect Ratio",
                    options=["16:9", "9:16"],
                    index=0,
                    help="16:9 for YouTube / Desktop, 9:16 for Instagram Reels / Shorts.",
                    key="v_aspect_ratio_select",
                )
            with col_sub2:
                resolution = st.selectbox(
                    "🖥️ Video Resolution",
                    options=["720p", "1080p"],
                    index=0,
                    help="720p (HD, $0.09/sec ~₹62/10s) or 1080p (Full HD, $0.12/sec ~₹83/10s).",
                    key="v_resolution_select",
                )
            st.caption("Pricing: **720p** = $0.09/sec (~₹62/10s)  |  **1080p** = $0.12/sec (~₹83/10s)  |  **End Card** = $0.00 (Local Pillow)")

        st.divider()
        effective_key = backend_key if has_api_key else ""

        st.markdown("""
        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.5rem;">
            <h4 style="margin: 0;" class="gold-text">🎙️ AI Script Writer & Voiceover Studio</h4>
            <span class="status-badge status-verified">Step 1: Script Approval</span>
        </div>
        <p style="color: #94a3b8; font-size: 0.9rem; margin-top: 0;">
            Gemini reads your project JSON, festival theme (<strong>{}</strong>), and target duration (<strong>{}s</strong>) to write 3 tailored script options.
            Pick one, edit it directly on this page, and synthesize a crystal-clear Indian-English voiceover to mix over the music.
        </p>
        """.format(selected_festival, video_length), unsafe_allow_html=True)

        cache_key = f"{project_data_obj.name}_{selected_festival}_{video_length}"
        need_new_scripts = (
            "script_options" not in st.session_state
            or st.session_state.get("script_cache_key") != cache_key
        )

        if need_new_scripts:
            # Build precision fact-based options instantly (0ms latency)
            prof = get_script_timing_profile(video_length)
            from script_writer import _build_fact_based_options
            st.session_state["script_options"] = _build_fact_based_options(project_data_obj, selected_festival, prof)
            st.session_state["script_cache_key"] = cache_key
            st.session_state["selected_script_idx"] = 0
            st.session_state["approved_script"] = st.session_state["script_options"][0].text
            st.session_state["script_text_input"] = st.session_state["script_options"][0].text
            st.session_state["preview_vo_path"] = None

        script_opts = st.session_state.get("script_options", [])

        # Display 3 Option Cards
        card_cols = st.columns(3)
        opt_emojis = ["🪔", "💎", "🏰"]
        for i, s_opt in enumerate(script_opts):
            with card_cols[i]:
                st.markdown(f"""
                <div style="background: rgba(18, 24, 38, 0.7); border: 1px solid rgba(212, 175, 55, 0.3); border-radius: 10px; padding: 14px; min-height: 180px;">
                    <div style="color: #D4AF37; font-weight: 700; font-size: 0.95rem;">{opt_emojis[i % len(opt_emojis)]} {s_opt.title}</div>
                    <div style="color: #94a3b8; font-size: 0.8rem; margin: 4px 0 10px 0;">
                        <em>{s_opt.tone}</em> • {s_opt.word_count} words (~{s_opt.estimated_speech_seconds:.0f}s)
                    </div>
                    <div style="color: #e2e8f0; font-size: 0.85rem; line-height: 1.45; font-style: italic;">
                        "{s_opt.text}"
                    </div>
                </div>
                """, unsafe_allow_html=True)

        st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)

        def _on_script_select():
            raw_choice = st.session_state.get("script_radio_choice", 0)
            try:
                chosen_idx = int(raw_choice)
            except (ValueError, TypeError):
                chosen_idx = 0

            if not (0 <= chosen_idx < len(script_opts)):
                chosen_idx = 0

            st.session_state["selected_script_idx"] = chosen_idx
            st.session_state["script_radio_choice"] = chosen_idx
            chosen_text = script_opts[chosen_idx].text if script_opts else ""
            st.session_state["approved_script"] = chosen_text
            st.session_state["script_text_input"] = chosen_text
            st.session_state["preview_vo_path"] = None

        try:
            current_script_idx = int(st.session_state.get("selected_script_idx", 0))
        except (ValueError, TypeError):
            current_script_idx = 0
        if not (0 <= current_script_idx < len(script_opts)):
            current_script_idx = 0
        st.session_state["selected_script_idx"] = current_script_idx
        if "script_radio_choice" in st.session_state and not isinstance(st.session_state["script_radio_choice"], int):
            st.session_state["script_radio_choice"] = current_script_idx

        col_pick, col_regen = st.columns([3, 1], gap="small")
        with col_pick:
            st.radio(
                "Select a script option to approve & customize:",
                options=list(range(len(script_opts))),
                format_func=lambda idx: f"Option {idx+1}: {script_opts[idx].title} ({script_opts[idx].tone})",
                index=current_script_idx,
                key="script_radio_choice",
                on_change=_on_script_select,
            )
        with col_regen:
            st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
            if st.button("🔄 Regenerate Ideas", use_container_width=True, key="btn_regen_scripts"):
                with st.spinner("Writing fresh script variants..."):
                    st.session_state["script_options"] = generate_script_options(
                        project=project_data_obj,
                        festival=selected_festival,
                        duration=video_length,
                        api_key=effective_key,
                    )
                    st.session_state["selected_script_idx"] = 0
                    st.session_state["approved_script"] = st.session_state["script_options"][0].text
                    st.session_state["script_text_input"] = st.session_state["script_options"][0].text
                    st.session_state["preview_vo_path"] = None
                    st.rerun()

        # Editable Script Area
        st.markdown("##### ✏️ Review & Fine-tune Voiceover Copy")
        edited_script = st.text_area(
            "Approved Voiceover Text (You have complete editorial control):",
            value=st.session_state.get("approved_script", script_opts[0].text if script_opts else ""),
            height=100,
            key="script_editor_area",
            help="Edit the words spoken by the voiceover. The RERA end card handles phone, price, and legal details.",
        )
        st.session_state["approved_script"] = edited_script

        # Timing analysis & word-count meter
        time_profile = get_script_timing_profile(video_length)
        speaking_window = time_profile["speaking_seconds"]
        word_count = len(edited_script.strip().split()) if edited_script.strip() else 0
        est_speech_time = round(word_count / 2.0, 1)

        s_col1, s_col2 = st.columns([1.5, 3.5])
        with s_col1:
            st.caption(f"📝 **{word_count} words** (~{est_speech_time:.1f}s speech)")
        with s_col2:
            if est_speech_time > speaking_window + 0.8:
                st.caption(f"⚠️ Script is long for {video_length}s ad ({est_speech_time:.1f}s > {speaking_window:.1f}s window).")
            else:
                st.caption(f"✓ Fits within {speaking_window:.1f}s voice window before legal endcard.")

        # Voiceover Audio Generation / Preview controls
        col_vo1, col_vo2 = st.columns([1, 1], gap="medium")
        with col_vo1:
            voice_choice = st.selectbox(
                "🎙️ Voiceover Style",
                options=["en-IN-NeerjaNeural", "en-IN-PrabhatNeural"],
                format_func=lambda x: "Neerja (Female - Warm, Premium Indian-English)" if "Neerja" in x else "Prabhat (Male - Confident, Elegant Indian-English)",
                index=0,
                key="v_engine_select",
            )
        with col_vo2:
            st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
            gen_vo_preview = st.button("🎧 Synthesize & Preview Voiceover Audio", use_container_width=True, key="btn_synth_vo")

        cache_dir = Path("cache")
        cache_dir.mkdir(parents=True, exist_ok=True)

        if gen_vo_preview:
            with st.spinner("🎙️ Synthesizing warm Indian-English voiceover..."):
                preview_path = cache_dir / f"vo_preview_{selected_festival.lower()}_{video_length}s.mp3"
                try:
                    vo_res = generate_indian_voiceover(
                        script_text=edited_script,
                        output_path=preview_path,
                        api_key=effective_key,
                        voice_name=voice_choice,
                        max_seconds=speaking_window,
                    )
                    st.session_state["preview_vo_path"] = str(preview_path)
                    st.success("✅ Voiceover synthesized successfully!")
                except Exception as exc:
                    st.error(f"Voiceover generation failed: {exc}")

        if st.session_state.get("preview_vo_path") and Path(st.session_state["preview_vo_path"]).exists():
            st.audio(st.session_state["preview_vo_path"], format="audio/mp3")

        # Background Music controls & preview
        st.markdown("##### 🎵 Background Music Score")
        col_m1, col_m2 = st.columns([1, 1], gap="medium")
        with col_m1:
            music_style_choice = st.selectbox(
                "Choose Background Score",
                options=["sitar", "piano", "auto"],
                format_func=lambda x: {
                    "sitar": "🪕 Festive Sitar & Shehnai (Celebratory Indian)",
                    "piano": "🎹 Elegant Piano & Ambient (Modern Luxury)",
                    "auto": f"Auto (Matches theme: {'Festive Sitar' if selected_festival != 'None' else 'Elegant Piano'})",
                }[x],
                index=0,
                key="v_music_style_select",
                help="Choose between celebratory Indian Sitar or refined western Piano ambient score.",
            )
        with col_m2:
            resolved_track = selected_festival if music_style_choice == "auto" else music_style_choice
            preview_file = (
                "assets/music/festive_indian.mp3"
                if resolved_track == "sitar" or (resolved_track not in ("piano", "None", "Family"))
                else "assets/music/luxury_ambient.mp3"
            )
            if active_music_path and Path(active_music_path).exists():
                st.caption(f"🎶 Using custom uploaded music: `{Path(active_music_path).name}`")
                st.audio(active_music_path)
            elif Path(preview_file).exists():
                st.caption(f"🎧 Preview: **{'Festive Sitar & Shehnai' if 'festive' in preview_file else 'Luxury Piano & Ambient'}**")
                st.audio(preview_file)

        # Audio ducking controls
        st.markdown("##### 🎚️ Audio Ducking & Levels")
        col_vol1, col_vol2 = st.columns(2)
        with col_vol1:
            music_volume = st.slider("Music Level Under Voiceover (%)", min_value=5, max_value=40, value=18, step=1,
                                     help="Background music dips to this volume while the voiceover speaks, so words remain crisp.",
                                     key="v_music_duck_slider")
        with col_vol2:
            veo_ambient = st.checkbox("Include subtle Veo 3.1 video-native ambient effects", value=True,
                                      help="Blends Veo 3.1 Fast native audio at -18dB for subtle realism.",
                                      key="v_veo_ambient_cb")

        # ─────────────────────────────────────────────
        # Section 5: Storyboard Planning & Scene Prompts
        # ─────────────────────────────────────────────
        st.divider()
        st.markdown("### 📋 4. Storyboard Planning & 5-Scene Prompt Guide")

        approved_renders = filter_approved_renders(active_renders)
        user_script = st.session_state.get("approved_script", "").strip() or None
        logo_ok = bool(active_logo_path and Path(active_logo_path).exists())
        plan: Optional[AdPlan] = None

        try:
            if use_scene_agent:
                with st.spinner("🤖 Gemini scene agent is planning..."):
                    plan = plan_with_agent(
                        project_data_obj, approved_renders, 60 if make_all_versions else video_length,
                        selected_festival, aspect_ratio, resolution,
                        script=user_script if (not make_all_versions or video_length == 60) else None,
                        logo_available=logo_ok, api_key=effective_key,
                    )
            else:
                plan = plan_video_ad(
                    project=project_data_obj,
                    renders=approved_renders,
                    requested_duration=video_length,
                    festival=selected_festival,
                    aspect=aspect_ratio,
                    resolution=resolution,
                    script=user_script,
                    logo_available=logo_ok,
                )
        except Exception as e:
            st.error(f"Planning Error: {e}")

        if plan:
            versions = plan_all_versions(plan) if make_all_versions else [plan]
            primary_plan = versions[0]

            st.markdown(f"""
            <div style="background: rgba(31, 42, 68, 0.35); border: 1px solid rgba(212, 175, 55, 0.25); border-radius: 10px; padding: 12px 18px; margin-bottom: 12px;">
                <strong>Target Duration:</strong> {primary_plan.requested_duration}s &nbsp;|&nbsp;
                <strong>Scene Clips:</strong> {len(primary_plan.scenes)} AI Video Scenes ({sum(s.duration_seconds for s in primary_plan.scenes)}s) &nbsp;|&nbsp;
                <strong>Legal End Card:</strong> {primary_plan.endcard_duration}s &nbsp;|&nbsp;
                <strong>Total Plan:</strong> {primary_plan.final_duration:.1f}s &nbsp;|&nbsp;
                <strong>Aspect Ratio:</strong> {primary_plan.aspect} ({resolution})
            </div>
            """, unsafe_allow_html=True)

            # Scene cards with untruncated prompts
            for s in primary_plan.scenes:
                s_type = (s.render_type or s.source_type or "scene").upper()
                with st.expander(f"🎬 Scene {s.index}: {s.name} ({s.duration_seconds:.1f}s) — {s_type}", expanded=True):
                    sc1, sc2 = st.columns([1, 2], gap="medium")
                    with sc1:
                        if s.render_path and Path(s.render_path).exists():
                            st.image(s.render_path, caption=f"Base Render: {Path(s.render_path).name}", use_container_width=True)
                        else:
                            st.info("AI-Generated Scene (Text-to-Video)")
                        st.caption(f"**Camera Move:** `{s.camera_move}`")
                        st.caption(f"**Veo Mode:** `{s.veo_mode}` ({s.veo_duration}s clip)")
                    with sc2:
                        st.markdown("**Complete AI Video Prompt (Sent to Veo 3.1 Fast):**")
                        st.text_area(f"Scene {s.index} Prompt", value=s.prompt, height=120, key=f"v_prompt_area_{s.index}", label_visibility="collapsed")

            with st.expander(f"🏁 Scene {len(primary_plan.scenes)+1}: Brand & Legal End Card ({primary_plan.endcard_duration}s) — LOCAL PILLOW", expanded=False):
                st.markdown(f"""
                - **Headline:** {primary_plan.end_card.get('headline', 'Welcome to ' + project_data_obj.name)}
                - **Call to Action:** {primary_plan.end_card.get('subhead', primary_plan.end_card.get('cta', 'Elevated living every day'))}
                - **Contact:** {project_data_obj.marketing_phone or '+91 98765 43210'}
                - **RERA Compliance Strip:** `RERA No: {project_data_obj.rera_number}`
                - **Cost:** **$0.00** (Locally rendered using Pillow — No AI call)
                """)

            # Cost estimation table
            st.markdown("##### 💵 Transparent Cost Estimation Matrix")
            rate_per_sec = 0.09 if resolution == "720p" else 0.12
            total_veo_secs = sum(s.duration_seconds for s in primary_plan.scenes)
            total_veo_cost_usd = total_veo_secs * rate_per_sec
            inr_rate = 87.5
            total_veo_cost_inr = total_veo_cost_usd * inr_rate

            st.markdown(f"""
            <table style="width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 0.9rem;">
                <tr style="border-bottom: 1px solid rgba(255,255,255,0.1); background: rgba(255,255,255,0.03);">
                    <th style="text-align: left; padding: 8px;">Production Item</th>
                    <th style="text-align: center; padding: 8px;">Units</th>
                    <th style="text-align: right; padding: 8px;">USD Rate</th>
                    <th style="text-align: right; padding: 8px;">Estimated USD ($)</th>
                    <th style="text-align: right; padding: 8px;">Estimated INR (₹)</th>
                </tr>
                <tr style="border-bottom: 1px solid rgba(255,255,255,0.05);">
                    <td style="padding: 8px;">Veo 3.1 Fast AI Video Generation ({resolution})</td>
                    <td style="text-align: center; padding: 8px;">{total_veo_secs}s ({len(primary_plan.scenes)} scenes)</td>
                    <td style="text-align: right; padding: 8px;">${rate_per_sec:.2f}/sec</td>
                    <td style="text-align: right; padding: 8px; color: #10B981; font-weight: 600;">${total_veo_cost_usd:.2f}</td>
                    <td style="text-align: right; padding: 8px; color: #10B981; font-weight: 600;">₹{total_veo_cost_inr:.2f}</td>
                </tr>
                <tr style="border-bottom: 1px solid rgba(255,255,255,0.05);">
                    <td style="padding: 8px;">Gemini 2.5 Flash Script Writer</td>
                    <td style="text-align: center; padding: 8px;">3 script ideas</td>
                    <td style="text-align: right; padding: 8px;">Included</td>
                    <td style="text-align: right; padding: 8px;">$0.00</td>
                    <td style="text-align: right; padding: 8px;">₹0.00</td>
                </tr>
                <tr style="border-bottom: 1px solid rgba(255,255,255,0.05);">
                    <td style="padding: 8px;">Indian-English Voiceover Studio</td>
                    <td style="text-align: center; padding: 8px;">Full Narration</td>
                    <td style="text-align: right; padding: 8px;">Included</td>
                    <td style="text-align: right; padding: 8px;">$0.00</td>
                    <td style="text-align: right; padding: 8px;">₹0.00</td>
                </tr>
                <tr style="border-bottom: 1px solid rgba(255,255,255,0.05);">
                    <td style="padding: 8px;">Legal RERA End Card & Disclaimers</td>
                    <td style="text-align: center; padding: 8px;">{primary_plan.endcard_duration}s card</td>
                    <td style="text-align: right; padding: 8px;">Local Pillow</td>
                    <td style="text-align: right; padding: 8px;">$0.00</td>
                    <td style="text-align: right; padding: 8px;">₹0.00</td>
                </tr>
                <tr style="font-weight: 700; background: rgba(212, 175, 55, 0.1);">
                    <td style="padding: 10px; color: #D4AF37;">TOTAL ESTIMATED COST</td>
                    <td style="text-align: center; padding: 10px;">{primary_plan.final_duration:.1f}s Video</td>
                    <td style="text-align: right; padding: 10px;">-</td>
                    <td style="text-align: right; padding: 10px; color: #D4AF37;">${total_veo_cost_usd:.2f} USD</td>
                    <td style="text-align: right; padding: 10px; color: #D4AF37;">₹{total_veo_cost_inr:.2f} INR</td>
                </tr>
            </table>
            """, unsafe_allow_html=True)

            # ─────────────────────────────────────────────
            # Action: Generate Video Ad
            # ─────────────────────────────────────────────
            st.markdown("<div style='height: 15px;'></div>", unsafe_allow_html=True)
            action_btn = st.button("🎬 Generate Real-Estate Video Ad", type="primary", use_container_width=True, key="btn_run_video_ad")

            if action_btn:
                output_dir = Path("output")
                output_dir.mkdir(parents=True, exist_ok=True)
                clean_pname = project_data_obj.name.replace(" ", "_").lower()
                clean_fest = selected_festival.replace(" ", "_").lower()
                clean_aspect = aspect_ratio.replace(":", "_")

                status_box = st.status("🚀 Producing Your Festive Video Ad...", expanded=True)
                veo = VeoClient(api_key=effective_key, dry_run=enable_simulation)

                # Step 1: Voiceover production
                st.write("🎙️ Synthesizing approved voiceover audio...")
                voiceover_dest = cache_dir / f"voiceover_{clean_fest}_{video_length}s.mp3"
                try:
                    generate_indian_voiceover(
                        script_text=st.session_state.get("approved_script", ""),
                        output_path=voiceover_dest,
                        api_key=effective_key,
                        voice_name=voice_choice,
                        max_seconds=primary_plan.final_duration - primary_plan.endcard_duration,
                    )
                except Exception as exc:
                    st.warning(f"Voiceover warning: {exc}. Proceeding with instrumental score.")
                    voiceover_dest = None

                # Step 2: Background Music
                st.write("🎵 Preparing festive instrumental music track...")
                music_dest = None
                if active_music_path and Path(active_music_path).exists():
                    music_dest = Path(active_music_path)
                else:
                    music_dest = cache_dir / f"music_{clean_fest}_{video_length}s.mp3"
                    build_music_track(
                        duration=int(video_length) + 3,
                        festival=selected_festival,
                        output_path=music_dest,
                        api_key=effective_key,
                        music_track=None if st.session_state.get("v_music_style_select", "auto") == "auto" else st.session_state.get("v_music_style_select"),
                    )

                # Step 3: Render Clips with Veo 3.1
                st.write(f"🎥 Rendering {len(primary_plan.scenes)} scenes with Veo 3.1 Fast ({'Simulated' if enable_simulation else 'Live API'})...")
                clip_paths: List[Path] = []
                for s in primary_plan.scenes:
                    st.write(f"  • Generating Scene {s.index}: {s.name} ({s.duration_seconds}s)...")
                    dest = cache_dir / f"clip_scene_{s.index}_{s.duration_seconds}s.mp4"
                    focus_val = next((r.focus for r in approved_renders if r.filepath == s.render_path), "center")
                    clip_file = veo.generate_scene_clip(
                        scene=s,
                        output_path=dest,
                        aspect=aspect_ratio,
                        resolution=resolution,
                        with_audio=veo_ambient,
                        focus=focus_val,
                    )
                    clip_paths.append(clip_file)

                # Step 4: Render Legal End Card
                st.write("🏁 Rendering legal RERA end card with Pillow...")
                endcard_dest = cache_dir / f"endcard_{clean_pname}_{clean_aspect}.mp4"
                create_endcard_clip(
                    project=project_data_obj,
                    duration=primary_plan.endcard_duration,
                    logo_path=active_logo_path,
                    festival=selected_festival,
                    aspect=aspect_ratio,
                    resolution=resolution,
                    output_path=endcard_dest,
                    card=primary_plan.end_card,
                )

                # Step 5: Assembly
                st.write("⚖️ Assembly & Legal RERA Overlays...")
                final_file = output_dir / f"{clean_pname}_{clean_fest}_{video_length}s_{clean_aspect}.mp4"
                duck_vol = music_volume / 100.0
                out_path, checks = assemble_final_video(
                    plan=primary_plan,
                    project=project_data_obj,
                    clip_paths=clip_paths,
                    endcard_path=endcard_dest,
                    music_path=music_dest,
                    output_path=final_file,
                    voiceover_path=voiceover_dest,
                    music_duck_volume=duck_vol,
                    logo_path=active_logo_path,
                    veo_ambient=veo_ambient,
                )

                status_box.update(label="🎉 Video Ad Export Complete & Verified!", state="complete", expanded=False)
                st.session_state["latest_video_export"] = (primary_plan, out_path, checks, voiceover_dest)

            # Display Video player if exported
            if "latest_video_export" in st.session_state:
                p_exp, out_path, checks, vo_dest = st.session_state["latest_video_export"]
                st.divider()
                st.markdown("### 🏆 Your Generated Festive Real-Estate Ad")

                v_col1, v_col2 = st.columns([3, 2], gap="large")
                with v_col1:
                    if out_path.exists():
                        st.video(str(out_path))
                        with open(out_path, "rb") as vf:
                            st.download_button(
                                label=f"⬇️ Download Video ({out_path.name})",
                                key="dl_main_video",
                                data=vf.read(),
                                file_name=out_path.name,
                                mime="video/mp4",
                                use_container_width=True,
                                type="primary",
                            )
                with v_col2:
                    st.markdown("#### ✅ Verification & Quality Report")
                    st.markdown(f"""
                    - **Project:** `{project_data_obj.name}`
                    - **Campaign:** `{template_choice}`
                    - **Exported Duration:** `{checks['actual_duration']}s` (tolerance: **{'PASSED' if checks['duration_passed'] else 'FLAGGED'}**)
                    - **Audio Production:** **{'🎙️ Indian-English AI Voiceover + Ducked Music' if vo_dest else '🎵 Festive Instrumental Music'}**
                    - **Legal RERA Bar:** `RERA No: {project_data_obj.rera_number}`
                    - **Compliance Check:** **{'✓ Present on every frame' if checks['rera_bar_verified'] else '⚠️ Check frames'}**
                    - **Estimated Cost:** `${p_exp.total_estimated_cost_usd:.2f} USD`
                    """)

                render_meta_publish_panel(
                    media_path=out_path,
                    project=project_data_obj,
                    festival=selected_festival,
                    key_prefix="meta_video",
                    simulation=enable_simulation,
                    is_story_format="9_16" in out_path.name or "9:16" in str(aspect_ratio),
                )


    # ═════════════════════════════════════════════════════════════════
    # STUDIO TAB 2: FESTIVE POSTER GENERATOR
    # ═════════════════════════════════════════════════════════════════
    with tab_poster:
        st.markdown("#### 🎨 Festive Real-Estate Poster Generator")
        st.caption("Pillow Typography & Layout Compositor — Creates high-resolution, RERA-verified social posters in Instagram Post (4:5) and Story (9:16) formats.")

        col_p1, col_p2 = st.columns([1, 1], gap="medium")

        with col_p1:
            st.markdown("##### 1. Poster Template Style")
            template_options = {k: v[0] for k, v in TEMPLATES.items()}
            selected_template = st.selectbox(
                "Choose a layout style",
                options=list(template_options.keys()),
                format_func=lambda k: template_options[k],
                index=0,
                help="Each template has a distinct visual layout. All are 100% RERA-compliant.",
                key="poster_template_select",
            )
            st.caption(f"💡 {TEMPLATES[selected_template][1]}")

            # Choose which render to feature
            approved_renders = [r for r in active_renders if r.approved]
            if not approved_renders:
                approved_renders = active_renders

            if approved_renders:
                st.markdown("##### 2. Base Architectural Render")
                render_choices = [r.filename for r in approved_renders]
                selected_render_filename = st.selectbox(
                    "Select property render to feature on poster:",
                    options=render_choices,
                    key="poster_render_select",
                )
                chosen_render = next((r for r in approved_renders if r.filename == selected_render_filename), approved_renders[0])
                st.image(chosen_render.filepath, caption=f"Selected: {chosen_render.filename}", use_container_width=True)
            else:
                chosen_render = None
                st.warning("Please upload or approve at least one render image above.")

        with col_p2:
            st.markdown("##### 3. Headline Customization")
            cache_head_key = f"{project_data_obj.name}_{selected_festival}_headlines"
            if cache_head_key not in st.session_state:
                st.session_state[cache_head_key] = generate_headlines(project_data_obj, selected_festival)

            ai_headlines = st.session_state[cache_head_key]
            headline_choices = ai_headlines + ["Write my own"]

            h_pick = st.radio(
                "Select headline (max 8 words, strictly fact-based):",
                options=headline_choices,
                index=0,
                key="poster_headline_radio",
            )

            if h_pick == "Write my own":
                custom_headline = st.text_input("Enter your custom headline:", value=ai_headlines[0], key="poster_custom_h")
                final_headline = custom_headline.strip()
            else:
                final_headline = h_pick

            words_in_h = len(final_headline.split()) if final_headline else 0
            st.caption(f"✓ {words_in_h} words.")

            # Format Selection
            st.markdown("##### 4. Active Poster Sizes")
            col_s1, col_s2 = st.columns(2)
            gen_ig_post = col_s1.checkbox("📷 Instagram Post (4:5, 1080×1350)", value=True, key="p_size_ig")
            gen_ig_story = col_s2.checkbox("📱 Instagram Story (9:16, 1080×1920)", value=True, key="p_size_story")

            # Festive Background Option
            st.markdown("##### 5. Festive Background Style")
            use_nano_banana = st.checkbox(
                "✨ Enhance with Nano Banana Festive AI (Diyas, fireworks, dusk illumination)",
                value=True,
                help="Applies Google Gemini Nano Banana (gemini-2.5-flash-image) to generate authentic festival atmosphere while preserving 100% of the building architecture.",
                key="use_nano_banana_cb",
            )

            # Cost Breakdown Box
            poster_count = (1 if gen_ig_post else 0) + (1 if gen_ig_story else 0)
            cost_per_img = 0.03 if (use_nano_banana and not enable_simulation and effective_key) else 0.0
            total_poster_usd = cost_per_img * poster_count
            total_poster_inr = total_poster_usd * 86.50

            st.markdown(f"""
            <div style="background: rgba(31, 42, 68, 0.4); border: 1px solid #10B981; border-radius: 10px; padding: 12px; margin: 15px 0;">
                <h5 style="margin: 0; color: #10B981;">💵 Poster Cost Breakdown</h5>
                <div style="color: #cbd5e1; font-size: 0.88rem; margin-top: 4px;">
                    • <strong>Nano Banana Festive Background:</strong> {"$0.03/image (~₹2.60)" if (use_nano_banana and not enable_simulation and effective_key) else "FREE / Simulation ($0.00)"}<br>
                    • <strong>Pillow Typography & Layout Compositor:</strong> FREE ($0.00 / ₹0.00)<br>
                    • <strong>High-Resolution RERA Disclosures:</strong> Included ($0.00 / ₹0.00)<br>
                    • <strong>Total Estimated Cost:</strong> <strong>${total_poster_usd:.2f} USD (₹{total_poster_inr:.2f} INR)</strong>
                </div>
            </div>
            """, unsafe_allow_html=True)

            generate_posters_btn = st.button("🎨 Generate Festive Posters", type="primary", use_container_width=True, key="btn_gen_posters")

        # Generate Poster execution
        if generate_posters_btn and chosen_render:
            with st.spinner("🎨 Creating your festive social posters with Nano Banana & Pillow..."):
                poster_cache_dir = Path("output/posters")
                poster_cache_dir.mkdir(parents=True, exist_ok=True)
                clean_pname = project_data_obj.name.replace(" ", "_").lower()
                clean_fest = selected_festival.replace(" ", "_").lower()

                results_posters = {}
                sizes_to_gen = []
                if gen_ig_post:
                    sizes_to_gen.append(("instagram_post", "Instagram Post (4:5)"))
                if gen_ig_story:
                    sizes_to_gen.append(("story", "Instagram Story (9:16)"))

                for sid, label in sizes_to_gen:
                    out_name = f"{clean_pname}_{clean_fest}_{sid}.png"
                    out_path = poster_cache_dir / out_name

                    if use_nano_banana:
                        sc = POSTER_SIZES.get(sid, {"width": 1080, "height": 1350, "aspect_ratio": "4:5"})
                        bg_out = poster_cache_dir / f"bg_{clean_fest}_{sid}.png"
                        try:
                            bg_to_use = generate_festive_background(
                                render_path=chosen_render.filepath,
                                festival=selected_festival,
                                width=sc["width"],
                                height=sc["height"],
                                aspect_ratio=sc["aspect_ratio"],
                                output_path=bg_out,
                                cache_dir=poster_cache_dir,
                                api_key=effective_key,
                                dry_run=enable_simulation,
                                force_refresh=False,
                            )
                        except Exception as bg_err:
                            st.warning(f"Note on festive background: {bg_err}. Using original render directly.")
                            bg_to_use = chosen_render.filepath
                    else:
                        bg_to_use = chosen_render.filepath

                    render_poster_with_template(
                        template=selected_template,
                        background_path=bg_to_use,
                        project=project_data_obj,
                        logo_path=active_logo_path,
                        headline=final_headline,
                        festival=selected_festival if selected_festival != "None" else "",
                        size_id=sid,
                        output_path=out_path,
                    )
                    results_posters[sid] = (out_path, label)

                st.session_state["active_generated_posters"] = results_posters
                st.success("🎉 Posters Generated Successfully!")

        # Display generated posters
        if st.session_state.get("active_generated_posters"):
            posters = st.session_state["active_generated_posters"]
            st.divider()
            st.markdown("### 🖼️ Your Generated Festive Posters")

            p_cols = st.columns(len(posters), gap="large")
            for idx, (sid, (p_path, label)) in enumerate(posters.items()):
                with p_cols[idx]:
                    st.markdown(f"#### {label}")
                    st.image(str(p_path), use_container_width=True)
                    with open(p_path, "rb") as pf:
                        st.download_button(
                            f"⬇️ Download {label}",
                            data=pf.read(),
                            file_name=p_path.name,
                            mime="image/png",
                            key=f"dl_poster_{sid}",
                            use_container_width=True,
                        )

            st.markdown("#### 🚀 Publish Posters to Meta")
            for sid, (p_path, label) in posters.items():
                render_meta_publish_panel(
                    media_path=p_path,
                    project=project_data_obj,
                    festival=selected_festival,
                    key_prefix=f"meta_poster_{sid}",
                    simulation=enable_simulation,
                    is_story_format=(sid == "story"),
                )

            # ZIP download button if multiple posters
            if len(posters) > 1:
                zip_buffer = io.BytesIO()
                with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
                    for sid, (p_path, _) in posters.items():
                        zf.write(p_path, arcname=p_path.name)
                zip_buffer.seek(0)
                st.download_button(
                    "📦 Download All Posters (ZIP)",
                    data=zip_buffer.getvalue(),
                    file_name=f"{project_data_obj.name.replace(' ', '_').lower()}_{selected_festival.lower()}_posters.zip",
                    mime="application/zip",
                    type="primary",
                    use_container_width=True,
                    key="dl_posters_zip",
                )


# ─────────────────────────────────────────────
# Section 5: Manage Meta ad campaigns
# ─────────────────────────────────────────────

st.divider()
st.markdown("### 📣 4. Meta Ad Campaigns")
render_meta_campaign_manager(simulation=enable_simulation)
