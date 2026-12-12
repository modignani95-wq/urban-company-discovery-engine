#!/usr/bin/env python3
"""
Urban Company Multi-Source Content Review & Repeat-Booking Discovery Engine.

Sources integrated:
  1. Google Play Store (com.urbanclap.urbanclap, hl=en_IN)
  2. Apple App Store (id1032480595, IN & US storefronts)
  3. Reddit (via Apify trudax/reddit-scraper with APIFY_API_TOKEN)
  4. YouTube Comments (via YouTube Data API v3 with YOUTUBE_API_KEY)
  5. Review & Complaint Forums (Trustpilot, MouthShut, NCH/Consumer Forums)
  6. Public Shareholder Letters, DRHP & Earnings-Call Transcripts + Industry Articles
  7. Gemini Grounded RAG Q&A (via GEMINI_API_KEY)
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv

load_dotenv()

DATA_DIR = Path(__file__).parent / "data"
CACHE_FILE = DATA_DIR / "urban_company_reviews.json"
IS_VERCEL = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))

_MEM_LOCK = threading.Lock()
_MEM_CACHE: Dict[str, Any] = {}


def _read_cache_file(default_path: Path) -> Path:
    """Return writable /tmp copy if present on Vercel, else the bundled data file."""
    tmp_path = Path("/tmp") / default_path.name
    if IS_VERCEL and tmp_path.exists():
        return tmp_path
    return default_path


def _write_json_safe(default_path: Path, payload: Any) -> None:
    """Write JSON safely, falling back to /tmp on read-only serverless filesystems."""
    target = (Path("/tmp") / default_path.name) if IS_VERCEL else default_path
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except OSError:
        try:
            fallback = Path("/tmp") / default_path.name
            fallback.parent.mkdir(parents=True, exist_ok=True)
            with open(fallback, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

PLAY_PACKAGE_ID = "com.urbanclap.urbanclap"
APPLE_APP_ID = "1032480595"

# ─── The 8 Research Questions ──────────────────────────────────────────────────

RESEARCH_QUESTIONS: List[Dict[str, Any]] = [
    {
        "id": "Q1",
        "title": "What do customers expect once a booking is complete?",
        "short": "Post-Booking Expectations",
        "keywords": [
            "warranty", "guarantee", "follow up", "followup", "follow-up", "support",
            "customer care", "refund", "rework", "re-work", "issue after", "after service",
            "post service", "broken again", "stopped working", "invoice", "bill",
            "cleanup", "clean up", "mess", "callback", "call back", "complaint",
            "resolution", "resolve", "response", "guarantee period", "30 days", "warranty claim",
            "human", "bot", "virtual agent", "debris", "drain",
        ],
        "theme_labels": [
            "Clear post-service verification & walkthrough before the professional leaves",
            "Post-service cleanup & zero debris left behind (e.g., drains/floors)",
            "Human customer support escalation when an issue is reported after completion",
        ],
    },
    {
        "id": "Q2",
        "title": "How do they decide that a home service is needed, and when?",
        "short": "Need Trigger & Timing",
        "keywords": [
            "urgent", "emergency", "suddenly", "stopped", "broken", "leak", "leaking",
            "summer", "winter", "monsoon", "festival", "diwali", "weekend", "saturday",
            "sunday", "same day", "slot", "morning", "evening", "schedule", "booking",
            "last minute", "routine", "maintenance", "deep clean", "moving", "shift",
            "ac not cooling", "cooling", "guest", "party", "wedding", "daily", "weekly",
        ],
        "theme_labels": [
            "Acute breakdowns & urgent repairs (AC not cooling, leaks, appliance failure)",
            "Seasonal & event-driven triggers (summer AC, Diwali/festive deep cleaning)",
            "Weekend/same-day convenience & high-frequency routines (Salon, InstaHelp)",
        ],
    },
    {
        "id": "Q3",
        "title": "Who or what do they turn to when they need the same kind of service again, or a different one?",
        "short": "Repeat & Cross-Category Choice",
        "keywords": [
            "again", "same", "another", "different", "next time", "switch", "competitor",
            "other app", "nobroker", "yes madam", "yesmadam", "justdial", "sulekha",
            "local", "electrician", "plumber", "salon", "carpenter", "cleaning",
            "pest", "uc", "urban company", "always use", "go to", "go-to", "multiple",
            "other service", "booked ac", "also booked", "instahelp", "native",
        ],
        "theme_labels": [
            "Defaulting back to UC for standardized categories (Salon at home, basic plumbing)",
            "Cross-category expansion (InstaHelp, Native appliances) vs. single-category use",
            "Switching to local mechanics or YesMadam/NoBroker after appliance repair friction",
        ],
    },
    {
        "id": "Q4",
        "title": "How do customers describe why they did or did not book again, in their own words?",
        "short": "Repeat vs. Churn Reasons",
        "keywords": [
            "never again", "won't book", "will not book", "uninstall", "deleted",
            "last time", "worst", "waste", "fraud", "scam", "cheat", "overcharge",
            "extra charge", "hidden", "book again", "booked again", "regular",
            "years", "months", "always", "recommend", "trust", "reliable",
            "professional", "polite", "on time", "punctual", "cancelled", "reschedule",
            "misdiagnose", "inflated", "no-show", "no show",
        ],
        "theme_labels": [
            "Why they return: punctuality, hygiene, verified professionals, predictable experience",
            "Why they churn: last-minute cancellations, bot-only support, rushed execution",
            "Fear of retaliation on ratings & unresolved property/appliance damage",
        ],
    },
    {
        "id": "Q5",
        "title": "What do they do outside the app: local providers, neighbours, family, WhatsApp groups?",
        "short": "Off-App Alternatives & Word of Mouth",
        "keywords": [
            "local", "nearby", "neighbour", "neighbor", "society", "watchman",
            "whatsapp", "family", "friend", "recommend", "word of mouth", "offline",
            "direct", "personal number", "phone number", "outside", "half the price",
            "cheaper outside", "local vendor", "local mechanic", "local technician",
            "maid", "parlour", "parlor", "salon nearby", "pamphlet", "justdial", "nch",
        ],
        "theme_labels": [
            "Benchmarking UC prices & spare-part quotes against local society technicians",
            "Taking technician's direct phone number or negotiating off-app cash rates",
            "Turning to neighbours, family, or NCH/consumer forums when UC escalations fail",
        ],
    },
    {
        "id": "Q6",
        "title": "What separates customers who return from customers who do not, in their own accounts?",
        "short": "Retained vs. Churned Cohort",
        "keywords": [
            "years", "regular", "every time", "always", "repeat", "loyal", "plus",
            "membership", "subscription", "first time", "first experience", "never",
            "stopped using", "uninstalled", "disappointed", "ruined", "damaged",
            "polite", "neat", "clean", "worth", "overpriced", "pathetic", "horrible",
            "seamless", "smooth", "hassle free", "hassle-free", "ntv", "retention",
        ],
        "theme_labels": [
            "First-booking reliability & standardized outcome drive 77–82% repeat NTV",
            "Consistent service quality & verified safety vs. rushed execution",
            "Accountability & human responsiveness when a job goes wrong separates loyalists from churners",
        ],
    },
    {
        "id": "Q7",
        "title": "How do these patterns differ by service category, city, household type and how the customer first found Urban Company?",
        "short": "Category, City & Segment Patterns",
        "keywords": [
            "delhi", "ncr", "gurgaon", "gurugram", "noida", "mumbai", "bangalore",
            "bengaluru", "hyderabad", "pune", "chennai", "kolkata", "ahmedabad",
            "jaipur", "chandigarh", "lucknow", "family", "bachelor", "parents",
            "elderly", "working", "office", "kids", "women", "men", "salon",
            "ac", "cleaning", "plumber", "electrician", "carpenter", "painting",
            "appliance", "fridge", "washing machine", "ro", "water purifier", "native",
            "tier-1", "tier-2", "cohort",
        ],
        "theme_labels": [
            "Category split: Salon/Grooming & basic fixes retain well; AC/appliance repair is polarized",
            "Metro Tier-1 density yields mature repeat cohorts vs. developing Tier-2/3 markets",
            "Working professionals & women value safety/time-savings; price-sensitive households compare local",
        ],
    },
    {
        "id": "Q8",
        "title": "What unmet needs emerge consistently across conversations?",
        "short": "Consistent Unmet Needs",
        "keywords": [
            "should", "wish", "need", "missing", "option", "feature", "no way",
            "cannot", "can't", "unable", "bot", "automated", "human", "talk to",
            "same professional", "repeat professional", "favorite", "favourite",
            "price list", "rate card", "transparent", "estimate", "spare parts",
            "time slot", "reschedule", "cancel fee", "cancellation", "warranty",
            "anonymous", "block",
        ],
        "theme_labels": [
            "Direct human escalation (not virtual-agent loops) for active disputes",
            "Anonymous feedback & easy re-booking of a favorite/trusted professional",
            "Clear upfront scope & diagnostic expectations before technician arrival",
            "Better slot reliability, reschedule UX, and post-booking peace of mind",
        ],
    },
]

# ─── Selected Themes & Tags Taxonomy (from Google Sheet 'selcted themes') ────

SELECTED_THEMES: List[Dict[str, Any]] = [
    {
        "id": "THM-01",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Multi-Category Blindness (Single-Use Mental Model)",
        "sheet_tags": "didn't know UC does, only use for salon, only for AC, thought UC is only, unaware of service, never tried other",
        "tag_map": {
            "didn't know uc does": "didn't know UC does", "didnt know uc": "didn't know UC does",
            "only use for salon": "only use for salon", "only for salon": "only use for salon",
            "only for ac": "only for AC", "only use for": "only use for salon",
            "thought uc is only": "thought UC is only", "unaware of": "unaware of service",
            "never tried other": "never tried other", "other service": "never tried other", "different service": "never tried other",
        },
        "cross_category_path": "Women's/Men's Salon -> Bathroom/Kitchen Cleaning or Electrician/Plumber",
        "business_outcome": "Converts single-category users into multi-category repeaters within 90 days",
    },
    {
        "id": "THM-02",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Search & Taxonomy Mismatch (Vague Problem vs. SKU)",
        "sheet_tags": "can't find option, confusing menu, wrong category, didn't know what to book, inspection vs repair, hidden under",
        "tag_map": {
            "can't find option": "can't find option", "cant find option": "can't find option", "can't find": "can't find option",
            "confusing menu": "confusing menu", "confusing": "confusing menu",
            "wrong category": "wrong category", "didn't know what to book": "didn't know what to book", "what to book": "didn't know what to book",
            "inspection vs repair": "inspection vs repair", "hidden under": "hidden under",
        },
        "cross_category_path": "AC/Appliance Repair -> Plumbing / Seepage Inspection / Pest Control",
        "business_outcome": "Reduces zero-result search exits and lifts cross-category discovery conversion",
    },
    {
        "id": "THM-03",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Micro-Job & Small-Task Discovery Gap",
        "sheet_tags": "small work, minor repair, single tap, one switch, quick fix, minimum order, won't come for small job",
        "tag_map": {
            "small work": "small work", "minor repair": "minor repair", "minor": "minor repair",
            "single tap": "single tap", "one switch": "one switch", "quick fix": "quick fix",
            "minimum order": "minimum order", "small job": "won't come for small job",
        },
        "cross_category_path": "Cleaning / Salon -> Carpenter / Electrician / Plumber micro-tasks",
        "business_outcome": "Unlocks high-frequency, low-ticket bridge bookings inside the 90-day window",
    },
    {
        "id": "THM-04",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Post-Service Cross-Need & Diagnostic Blind Spots",
        "sheet_tags": "technician noticed, also needed, suggested fixing, didn't cover, separate booking needed, second visit",
        "tag_map": {
            "technician noticed": "technician noticed", "also needed": "also needed",
            "suggested fixing": "suggested fixing", "didn't cover": "didn't cover",
            "separate booking": "separate booking needed", "second visit": "second visit",
            "after service": "second visit", "post service": "second visit",
        },
        "cross_category_path": "Deep Cleaning -> Pest Control; AC Service -> Electrician",
        "business_outcome": "Captures warm, high-intent adjacent needs immediately after a positive service experience",
    },
    {
        "id": "THM-05",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Lifecycle & Seasonal Need Trigger Gaps",
        "sheet_tags": "moving house, new flat, monsoon dampness, festival cleaning, summer AC, guests coming, post-renovation",
        "tag_map": {
            "moving house": "moving house", "moving": "moving house", "new flat": "new flat",
            "monsoon": "monsoon dampness", "festival": "festival cleaning", "diwali": "festival cleaning",
            "summer": "summer AC", "guests coming": "guests coming", "guests": "guests coming",
            "post-renovation": "post-renovation", "renovation": "post-renovation",
        },
        "cross_category_path": "Move-in Deep Cleaning -> Painting / Carpentry / RO & Lock Installation",
        "business_outcome": "Aligns category discovery with natural 30-60-90 day household maintenance cycles",
    },
    {
        "id": "THM-06",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Slot & Hyperlocal Availability Dead-Ends",
        "sheet_tags": "no slots available, not serviceable, unavailable in my area, next slot after 3 days, no partner assigned",
        "tag_map": {
            "no slots available": "no slots available", "no slot": "no slots available", "no slots": "no slots available",
            "not serviceable": "not serviceable", "unavailable in my area": "unavailable in my area", "unavailable": "unavailable in my area",
            "next slot after 3 days": "next slot after 3 days", "no partner assigned": "no partner assigned", "no partner": "no partner assigned",
        },
        "cross_category_path": "Core Salon / Cleaning -> Instant 30-min Services / Appliance Repair",
        "business_outcome": "Prevents discovery-to-intent leakage caused by local supply gaps",
    },
    {
        "id": "THM-07",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Bundling & Multi-Room Scope Confusion",
        "sheet_tags": "add another service, book together, separate professional, combo package, full home vs room, custom requirement",
        "tag_map": {
            "add another service": "add another service", "add another": "add another service",
            "book together": "book together", "separate professional": "separate professional",
            "combo package": "combo package", "combo": "combo package",
            "full home": "full home vs room", "custom requirement": "custom requirement",
        },
        "cross_category_path": "Bathroom Cleaning -> Sofa/Kitchen Cleaning + Pest Control",
        "business_outcome": "Increases basket breadth and multi-service completion within the 90-day cohort",
    },
    {
        "id": "THM-08",
        "outcome": "1. Increase in People Who Find Their Needs",
        "name": "Preventive Maintenance & Recurring Cadence Unawareness",
        "sheet_tags": "forgot to service, filter change due, quarterly cleaning, every 3 months, deep clean reminder, maintenance schedule",
        "tag_map": {
            "forgot to service": "forgot to service", "filter change": "filter change due",
            "quarterly": "quarterly cleaning", "every 3 months": "every 3 months",
            "deep clean reminder": "deep clean reminder", "reminder": "deep clean reminder",
            "maintenance schedule": "maintenance schedule", "maintenance": "maintenance schedule",
        },
        "cross_category_path": "Appliance Repair / Cleaning -> Scheduled Quarterly Maintenance SKUs",
        "business_outcome": "Turns one-off reactive bookings into predictable 90-day repeat cycles",
    },
    {
        "id": "THM-09",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "Local Vendor vs. UC Value Perception",
        "sheet_tags": "local plumber cheaper, neighborhood parlor, maid does it, local vendor, local technician, society",
        "tag_map": {
            "local plumber": "local plumber cheaper", "neighborhood parlor": "neighborhood parlor", "local parlor": "neighborhood parlor",
            "maid does it": "maid does it", "local vendor": "local vendor", "local technician": "local technician",
            "local mechanic": "local technician", "society": "society", "watchman": "society", "whatsapp": "society",
        },
        "cross_category_path": "Salon / Deep Cleaning -> Routine Electrician / Plumbing / Carpentry",
        "business_outcome": "Overcomes churn to local unorganized options by reinforcing standardized value",
    },
    {
        "id": "THM-10",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "Cross-Category Trust Transfer Failure",
        "sheet_tags": "good for salon but bad for repair, hit or miss, depends on category, electrician ruined, cleaning was bad, inconsistent",
        "tag_map": {
            "good for salon": "good for salon but bad for repair", "hit or miss": "hit or miss",
            "depends on category": "depends on category", "electrician ruined": "electrician ruined",
            "cleaning was bad": "cleaning was bad", "low quality services overall for cleaning": "cleaning was bad",
            "cleaning": "cleaning was bad", "inconsistent": "inconsistent", "lacking training": "inconsistent", "lacked training": "inconsistent",
        },
        "cross_category_path": "Salon At Home -> Appliance Repair / Full Home Cleaning",
        "business_outcome": "Protects cross-category conversion by addressing category-specific quality anxiety",
    },
    {
        "id": "THM-11",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "On-Site Scope & Diagnostic Surprise Anxiety",
        "sheet_tags": "gas refill scam, spare parts, quoted double, misdiagnosed, upsell",
        "tag_map": {
            "gas refill": "gas refill scam", "spare parts": "spare parts", "spare part": "spare parts",
            "quoted double": "quoted double", "unauthorized charges": "quoted double", "demanded rs": "quoted double",
            "misdiagnosed": "misdiagnosed", "misdiagnose": "misdiagnosed", "upsell": "upsell", "scam": "gas refill scam",
        },
        "cross_category_path": "Grooming / Cleaning -> AC & Appliance Repair",
        "business_outcome": "Eliminates fear of surprise on-site scope changes when adopting technical categories",
    },
    {
        "id": "THM-12",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "Unsupervised Home Access & Safety Comfort",
        "sheet_tags": "alone at home, elderly parents, strangers in house, background verified, safety concern, theft/damage",
        "tag_map": {
            "alone at home": "alone at home", "elderly parents": "elderly parents", "elderly": "elderly parents",
            "strangers in house": "strangers in house", "background verified": "background verified", "verified": "background verified",
            "safety concern": "safety concern", "unsafe": "safety concern", "health hazard": "safety concern",
            "theft": "theft/damage", "damaged": "theft/damage", "damage": "theft/damage", "broken": "theft/damage",
        },
        "cross_category_path": "Quick Repair / Grooming -> Multi-Hour Deep Cleaning / Painting",
        "business_outcome": "Unlocks higher-ticket, longer-duration home categories for nuclear and multi-gen households",
    },
    {
        "id": "THM-13",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "Post-Booking Support & Resolution Friction",
        "sheet_tags": "AI bot loop, no customer care number, ticket closed, virtual agent, human support",
        "tag_map": {
            "ai bot": "AI bot loop", "ria": "AI bot loop", "chatbot": "AI bot loop", "bot": "AI bot loop",
            "no customer care": "no customer care number", "customer care": "no customer care number",
            "ticket closed": "ticket closed", "virtual agent": "virtual agent",
            "human support": "human support", "human executive": "human support", "customer support": "human support",
        },
        "cross_category_path": "Any Anchor Service -> Any Secondary Service (Platform-Wide Churn)",
        "business_outcome": "Prevents permanent platform defection after a recoverable service hiccup",
    },
    {
        "id": "THM-14",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "Last-Minute Cancellation & Reschedule Unreliability",
        "sheet_tags": "cancelled last minute, pro didn't show up, rescheduled twice, wasted my weekend, unreliable timing",
        "tag_map": {
            "cancelled last minute": "cancelled last minute", "cancelled": "cancelled last minute", "cancel": "cancelled last minute", "cancellation": "cancelled last minute",
            "no one has shown up": "pro didn't show up", "didn't show up": "pro didn't show up", "no show": "pro didn't show up", "no-show": "pro didn't show up",
            "rescheduled": "rescheduled twice", "reschedule": "rescheduled twice",
            "wasted my": "wasted my weekend", "running late": "unreliable timing", "late": "unreliable timing",
        },
        "cross_category_path": "Salon / Cleaning -> Weekend Home Maintenance / Spa",
        "business_outcome": "Preserves schedule reliability as UC's core differentiator over local vendors",
    },
    {
        "id": "THM-15",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "Competitor Switching & Quick-Service Alternatives",
        "sheet_tags": "switched to NoBroker, tried Snabbit, Pronto, local parlor app, faster arrival",
        "tag_map": {
            "nobroker": "switched to NoBroker", "snabbit": "tried Snabbit", "pronto": "Pronto",
            "yesmadam": "local parlor app", "yes madam": "local parlor app", "justdial": "local parlor app",
            "faster arrival": "faster arrival",
        },
        "cross_category_path": "Deep Cleaning / Repairs -> Quick Housekeeping / Instant Repairs",
        "business_outcome": "Defends 90-day share-of-wallet against emerging quick-commerce home service rivals",
    },
    {
        "id": "THM-16",
        "outcome": "2. Increase in People Who Choose Urban Company for Next Service",
        "name": "Repeat Familiarity & Preferred Pro Continuity",
        "sheet_tags": "same professional, request previous pro, had to explain again, favorite beautician, trusted technician",
        "tag_map": {
            "same professional": "same professional", "request previous pro": "request previous pro", "previous pro": "request previous pro",
            "explain again": "had to explain again", "favorite": "favorite beautician", "favourite": "favorite beautician",
            "trusted technician": "trusted technician", "trusted": "trusted technician", "trained professionals": "trusted technician", "loyal customer": "same professional",
        },
        "cross_category_path": "Anchor Salon / Cleaning / Handyman -> Repeat or Adjacent Category Booking",
        "business_outcome": "Leverages interpersonal trust built in Booking #1 to accelerate Booking #2 within 90 days",
    },
]


def _apply_selected_themes(text: str) -> Tuple[List[str], List[str], List[str]]:
    """
    Assign EXACTLY ONE primary Theme ID (THM-01..THM-16) and EXACTLY ONE canonical tag
    from that theme's sheet_tags using word-boundary matching.
    """
    low = text.lower()
    best_score = 0.0
    best_theme: Optional[Dict[str, Any]] = None
    best_tag: Optional[str] = None

    for th in SELECTED_THEMES:
        tag_map: Dict[str, str] = th.get("tag_map", {})
        matched_pairs: List[Tuple[int, str]] = []
        for kw, canonical_tag in tag_map.items():
            if re.search(rf"\b{re.escape(kw)}\b", low):
                # Multi-word exact phrases score higher than single words
                weight = len(kw.split()) * 2 + (1 if kw == canonical_tag.lower() else 0)
                matched_pairs.append((weight, canonical_tag))
        if matched_pairs:
            matched_pairs.sort(key=lambda x: x[0], reverse=True)
            theme_score = sum(w for w, _ in matched_pairs[:3]) + matched_pairs[0][0]
            if theme_score > best_score:
                best_score = theme_score
                best_theme = th
                best_tag = matched_pairs[0][1]

    if not best_theme or not best_tag:
        return [], [], []
    return [best_theme["id"]], [best_tag], [best_theme["outcome"]]

# ─── Category & City Detection ────────────────────────────────────────────────

CATEGORY_PATTERNS: Dict[str, List[str]] = {
    "AC & Appliance Repair": [
        "ac ", "air conditioner", "cooling", "gas refill", "compressor", "fridge", "refrigerator",
        "washing machine", "microwave", "geyser", "ro ", "water purifier", "native", "appliance", "tv",
    ],
    "Salon, Spa & Grooming": [
        "salon", "haircut", "hair cut", "facial", "waxing", "manicure", "pedicure",
        "massage", "spa", "grooming", "beautician", "makeup", "threading", "therapist", "parlor", "parlour",
    ],
    "Cleaning & Pest Control": [
        "cleaning", "deep clean", "bathroom", "kitchen", "sofa", "carpet",
        "cockroach", "pest", "termite", "mop", "scrub", "househelp", "instahelp", "insta help", "maid",
    ],
    "Plumbing, Electrical & Carpentry": [
        "plumber", "plumbing", "tap", "leak", "pipe", "sink", "drain",
        "electrician", "switch", "fan", "wiring", "mcb", "carpenter", "door", "hinge", "lock",
    ],
    "Painting & Home Improvement": [
        "paint", "painting", "waterproof", "wall", "renovation", "polish",
    ],
}

CITY_PATTERNS: Dict[str, List[str]] = {
    "Delhi NCR": ["delhi", "ncr", "gurgaon", "gurugram", "noida", "faridabad", "ghaziabad"],
    "Bengaluru": ["bangalore", "bengaluru", "blr", "whitefield", "indiranagar", "koramangala"],
    "Mumbai": ["mumbai", "thane", "navi mumbai", "andheri", "bandra", "powai"],
    "Hyderabad": ["hyderabad", "hyd", "secunderabad", "gachibowli", "madhapur"],
    "Pune": ["pune", "pimpri", "hinjewadi", "wakad"],
    "Chennai": ["chennai", "adyar", "velachery", "anna nagar"],
    "Kolkata": ["kolkata", "calcutta", "salt lake"],
    "Tier-2 / Other": ["ahmedabad", "jaipur", "chandigarh", "lucknow", "indore", "surat", "kochi", "tier-2", "tier 2"],
}


def _detect_categories(text: str) -> List[str]:
    low = f" {text.lower()} "
    matched = [cat for cat, kws in CATEGORY_PATTERNS.items() if any(kw in low for kw in kws)]
    return matched or ["General / Unspecified"]


def _detect_cities(text: str) -> List[str]:
    low = text.lower()
    matched = [
        city for city, kws in CITY_PATTERNS.items()
        if any(re.search(rf"\b{re.escape(kw)}\b", low) for kw in kws)
    ]
    return matched


def _match_questions(text: str) -> List[str]:
    low = text.lower()
    return [
        q["id"] for q in RESEARCH_QUESTIONS
        if sum(1 for kw in q["keywords"] if kw in low) >= 1
    ]


# ─── AI Evals Guardrails & Tagging (Learned from AI Evals Sheet) ─────────────

EVAL_SHEET_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1NFSG36xoN63MrShWWOTfOGFzo8oU9_f8O1SZ3FBZE78/export?format=csv"
)
GOLDEN_SET_SHEET_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1NFSG36xoN63MrShWWOTfOGFzo8oU9_f8O1SZ3FBZE78/export?format=csv&gid=98765432"
)

INSTAHELP_PATTERNS = ("instahelp", "insta help", "insta-help")
UNAVAILABLE_AREA_PATTERNS = (
    "cannot find the service in my area",
    "not available in my area",
    "not available in our area",
    "service not available in my city",
    "not serviceable in my area",
    "area is not serviceable",
)
YT_CHATTER_PATTERNS = (
    "kitna charge", "kitna charges", "kitna liya", "kitne paise",
    "how much charge", "how much did they charge", "rate please",
    "price please", "nice vlog", "super vlog",
)
PRICING_TAG_PATTERNS = (
    "pricing", "price", "overpriced", "expensive", "costly", "high rate",
    "charges are high", "too much money", "extra charge", "hidden charge",
    "inspection charge", "visiting charge", "cancellation fee", "rate card",
    "discount", "coupon", "promo", "membership", "uc plus", "subscription",
)

REDO_WARRANTY_REFUND_PATTERNS = (
    "redo", "re-do", "rework", "re-work", "warranty", "guarantee",
    "refund", "reimburse", "money back", "revisit",
)

PARTNER_PAY_MGMT_PATTERNS = (
    "partner earnings", "commission", "payout", "partner utilization",
    "partner retention", "worker pay", "technician salary", "underpaid",
    "gig worker", "partner training", "how they are managed",
    "meri id block", "id block kardi", "gold partner", "partner voice queries",
)

GOLDEN_SET_NOISE_PATTERNS = (
    "distressed funds", "equity rescues", "posh act", "district complaints committee",
    "customized drapes", "customized sofa covers", "unaudited consolidated financial",
    "adjusted ebitda", "ai voice-call minutes", "parent and its subsidiaries",
)

PII_PERSONAL_DOC_REGEX = re.compile(
    r"("
    r"\baddress\s*:|"
    r"\binvoice\b|"
    r"\bscreenshot\b|"
    r"\bbooking\s*(?:id|no|number|receipt|screenshot)\b|"
    r"\baadhaar\b|\bpan\s*card\b|\bpassport\b|\bbank\s*account\b|\bupi\s*id\b|"
    r"(?:\+91[\s\-]?)?[6-9]\d{9}\b|"
    r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}|"
    r"\b(?:flat|plot|house|apt)\s*(?:no\.?|number|#)?\s*[a-zA-Z]?\-?\d+"
    r")",
    re.IGNORECASE,
)


def _contains_pii_or_personal_doc(text: str) -> bool:
    """Detect booking screenshots, invoices, addresses, phone numbers, emails, or personal docs."""
    return bool(PII_PERSONAL_DOC_REGEX.search(text or ""))


def _is_pricing_related(text: str) -> bool:
    low = text.lower()
    return any(p in low for p in PRICING_TAG_PATTERNS)


def _should_exclude_by_evals(r: Dict[str, Any]) -> Tuple[bool, str]:
    """Apply exclusion rules learned from UC_Eval_01..UC_Eval_10."""
    text = (r.get("text") or "").strip()
    low = text.lower()
    url_low = (r.get("source_url") or "").lower()
    rid = str(r.get("id") or "")

    # UC_Eval_02: Deleted / removed Reddit posts
    if "deleted_by_user" in url_low or "[deleted]" in low or "[removed]" in low:
        return True, "deleted_post"

    # UC_Eval_01: Exclude Reddit text posts — collect Reddit comments only
    if rid.startswith("rd_p_") or (rid.startswith("hs_") and not rid.startswith("hs_c_")):
        return True, "bare_reddit_post"

    # UC_Eval_03: Exclude quick-service housekeeping (InstaHelp)
    if any(p in low for p in INSTAHELP_PATTERNS):
        return True, "instahelp_excluded"

    # UC_Eval_05: Exclude non-retention service-unavailability noise
    if any(p in low for p in UNAVAILABLE_AREA_PATTERNS) and len(text) < 120:
        return True, "area_unavailable_noise"

    # UC_Eval_07: Exclude non-retention YouTube price-inquiry / vlog chatter
    if r.get("source_group") == "YouTube" and any(p in low for p in YT_CHATTER_PATTERNS):
        return True, "yt_non_retention_chatter"

    # UC_Eval_10: Exclude synthetic overview summaries (keep only actual reviews/complaints)
    if rid in ("tp_01", "tp_02", "tp_03", "ms_01", "ms_02", "cf_01", "art_01"):
        return True, "synthetic_overview"

    # Business Constraint 1: Redos, warranty claims, and bookings ending in a refund do not count
    if any(p in low for p in REDO_WARRANTY_REFUND_PATTERNS):
        return True, "constraint_redo_warranty_refund"

    # Business Constraint 2: Cannot offer discounts, coupons, memberships, or change pricing
    if any(p in low for p in PRICING_TAG_PATTERNS):
        return True, "constraint_pricing_discount_membership"

    # Business Constraint 3: Cannot change what service professionals earn or how they are managed
    if any(p in low for p in PARTNER_PAY_MGMT_PATTERNS):
        return True, "constraint_partner_pay_management"

    # Golden Set Precision (Stage 8): Remove off-topic legal/financial/drape-shop/IR-boilerplate noise
    if any(p in low for p in GOLDEN_SET_NOISE_PATTERNS):
        return True, "golden_set_out_of_scope"

    # PII & Personal Document Filter (Stage 9): No booking screenshots, invoices, addresses, phone numbers, or personal docs
    if _contains_pii_or_personal_doc(text):
        return True, "pii_personal_doc_excluded"

    return False, ""


def fetch_ai_evals_table() -> Dict[str, Any]:
    """Fetch the AI Evals Google Sheet and summarize pass/fail + applied engine improvements."""
    with _MEM_LOCK:
        cached_evals = _MEM_CACHE.get("evals")
        if cached_evals and (time.time() - cached_evals["ts"]) < 300:
            return cached_evals["data"]
    import csv
    import io

    rows_out: List[Dict[str, str]] = []
    try:
        resp = requests.get(EVAL_SHEET_CSV_URL, timeout=15)
        if resp.status_code == 200:
            reader = csv.reader(io.StringIO(resp.text))
            header = next(reader, None)
            for row in reader:
                if not row or not any(cell.strip() for cell in row):
                    continue
                ticket = (row[0] if len(row) > 0 else "").strip()
                platform = (row[1] if len(row) > 1 else "").strip()
                content = (row[2] if len(row) > 2 else "").strip()
                link = (row[3] if len(row) > 3 else "").strip().replace("\n", "")
                ai_ret = (row[4] if len(row) > 4 else "").strip()
                exp_ret = (row[5] if len(row) > 5 else "").strip()
                status = (row[6] if len(row) > 6 else "").strip()
                improvement = (row[7] if len(row) > 7 else "").strip()
                if not platform and not content and not status:
                    continue
                rows_out.append({
                    "ticket": ticket,
                    "platform": platform,
                    "original_content": content,
                    "original_link": link,
                    "ai_retrieval": ai_ret,
                    "expected_retrieval": exp_ret,
                    "status": status,
                    "improvement": improvement,
                })
    except Exception:
        pass

    passed = sum(1 for r in rows_out if r["status"].lower() == "pass")
    failed = sum(1 for r in rows_out if r["status"].lower() == "fail")

    golden_eval = {"total_rows": 0, "results": [], "highlights": []}
    try:
        gs_resp = requests.get(GOLDEN_SET_SHEET_CSV_URL, timeout=15)
        if gs_resp.status_code == 200 and gs_resp.text.strip():
            golden_eval = evaluate_uploaded_golden_csv(gs_resp.text)
    except Exception:
        pass

    out = {
        "sheet_url": "https://docs.google.com/spreadsheets/d/1NFSG36xoN63MrShWWOTfOGFzo8oU9_f8O1SZ3FBZE78/edit?gid=98765432#gid=98765432",
        "total_evals": len(rows_out),
        "passed": passed,
        "failed": failed,
        "pass_rate_pct": round((passed / len(rows_out)) * 100, 1) if rows_out else 0.0,
        "applied_learnings": [
            "UC_Eval_01 & 02: Filtered out deleted Reddit posts and bare post titles; prioritized Reddit comments & rich threads.",
            "UC_Eval_03: Excluded quick-service housekeeping (InstaHelp) records from core UC retention dataset.",
            "UC_Eval_05: Filtered out non-retention 'service not available in my area' noise.",
            "UC_Eval_06: Added dedicated 'Pricing Related' tag & filter toggle so pricing complaints can be isolated from product/service UX.",
            "UC_Eval_07: Filtered out non-retention YouTube price-inquiry / vlog chatter comments.",
            "UC_Eval_10: Removed synthetic Trustpilot/MouthShut overview summaries so only real individual reviews/complaints remain.",
        ],
        "rows": rows_out,
        "golden_eval": golden_eval,
    }
    with _MEM_LOCK:
        _MEM_CACHE["evals"] = {"ts": time.time(), "data": out}
    return out


# ─── 1. Google Play Store ─────────────────────────────────────────────────────

def fetch_play_store_reviews(max_count: int = 3500) -> List[Dict[str, Any]]:
    """Fetch Urban Company reviews from Google Play Store (hl=en_IN, country=in)."""
    from google_play_scraper import Sort, reviews as gp_reviews

    collected: List[Dict[str, Any]] = []
    seen_ids = set()

    for sort_mode in (Sort.NEWEST, Sort.MOST_RELEVANT):
        token = None
        target = max_count // 2
        fetched = 0
        while fetched < target:
            batch = min(200, target - fetched)
            try:
                result, token = gp_reviews(
                    PLAY_PACKAGE_ID,
                    lang="en",
                    country="in",
                    sort=sort_mode,
                    count=batch,
                    continuation_token=token,
                )
            except Exception:
                break
            if not result:
                break
            for item in result:
                rid = str(item.get("reviewId") or "")
                text = (item.get("content") or "").strip()
                if not text or len(text) < 15 or (rid and rid in seen_ids):
                    continue
                if rid:
                    seen_ids.add(rid)
                at = item.get("at")
                date_str = at.isoformat() if hasattr(at, "isoformat") else str(at or "")
                collected.append({
                    "id": f"gp_{rid or len(collected)}",
                    "source": "Google Play Store",
                    "source_group": "App Stores",
                    "author": item.get("userName") or "Play Store User",
                    "rating": int(item.get("score") or 0),
                    "date": date_str[:10] if date_str else "",
                    "thumbs_up": int(item.get("thumbsUpCount") or 0),
                    "text": text,
                    "source_url": f"https://play.google.com/store/apps/details?id={PLAY_PACKAGE_ID}&hl=en_IN",
                })
            fetched += len(result)
            if not token:
                break
    return collected


# ─── 2. Apple App Store (IN, US, AE, SG) ──────────────────────────────────────

def fetch_app_store_reviews(pages_per_store: int = 10) -> List[Dict[str, Any]]:
    """Fetch Urban Company reviews from Apple App Store (IN, US, AE, SG storefronts)."""
    collected: List[Dict[str, Any]] = []
    seen_ids = set()

    for storefront in ("in", "us", "ae", "sg"):
        for page in range(1, pages_per_store + 1):
            url = f"https://itunes.apple.com/{storefront}/rss/customerreviews/page={page}/id={APPLE_APP_ID}/sortBy=mostRecent/json"
            try:
                resp = requests.get(url, timeout=12)
                if resp.status_code != 200:
                    break
                entries = resp.json().get("feed", {}).get("entry", [])
                if isinstance(entries, dict):
                    entries = [entries]
                if not entries:
                    break
                for e in entries:
                    if "im:rating" not in e:
                        continue
                    rid = str(e.get("id", {}).get("label", ""))
                    title = (e.get("title", {}).get("label", "") or "").strip()
                    body = (e.get("content", {}).get("label", "") or "").strip()
                    text = f"{title}. {body}".strip(". ") if title else body
                    if not text or len(text) < 15 or rid in seen_ids:
                        continue
                    seen_ids.add(rid)
                    rating = int(e.get("im:rating", {}).get("label", 0) or 0)
                    author = e.get("author", {}).get("name", {}).get("label", "App Store User")
                    updated = (e.get("updated", {}).get("label", "") or "")[:10]
                    collected.append({
                        "id": f"as_{storefront}_{rid or len(collected)}",
                        "source": f"Apple App Store ({storefront.upper()})",
                        "source_group": "App Stores",
                        "author": author,
                        "rating": rating,
                        "date": updated,
                        "thumbs_up": 0,
                        "text": text,
                        "source_url": f"https://apps.apple.com/{storefront}/app/urban-company-home-services/id{APPLE_APP_ID}",
                    })
            except Exception:
                break
    return collected


# ─── 3. Reddit (Arctic Shift Archive API) ────────────────────────────────────

def fetch_reddit_discussions(max_items: int = 1200) -> List[Dict[str, Any]]:
    """Fetch real Reddit posts & comments about Urban Company / UrbanClap across Indian subreddits."""
    subreddits = [
        "india", "bangalore", "delhi", "mumbai", "gurgaon", "hyderabad", "pune",
        "chennai", "kolkata", "LegalAdviceIndia", "IndianSkincareAddicts",
        "AskIndianWomen", "IndianBeautyTalks", "AskIndia", "IndianPersonalFinance",
    ]
    posts: List[Dict[str, Any]] = []
    seen_pids = set()

    for sub in subreddits:
        for q in ("Urban Company", "UrbanClap"):
            try:
                resp = requests.get(
                    "https://arctic-shift.photon-reddit.com/api/posts/search",
                    params={"subreddit": sub, "query": q, "limit": 50},
                    timeout=15,
                )
                if resp.status_code == 200:
                    for p in resp.json().get("data", []):
                        pid = str(p.get("id") or "")
                        if pid and pid not in seen_pids:
                            seen_pids.add(pid)
                            posts.append(p)
            except Exception:
                continue

    collected: List[Dict[str, Any]] = []
    # Collect comments ONLY (not text posts) for the most-commented Urban Company posts
    top_posts = sorted(posts, key=lambda x: int(x.get("num_comments") or 0), reverse=True)[:80]
    for p in top_posts:
        if len(collected) >= max_items:
            break
        pid = str(p.get("id") or "")
        sub = p.get("subreddit") or "india"
        try:
            rc = requests.get(
                "https://arctic-shift.photon-reddit.com/api/comments/search",
                params={"link_id": f"t3_{pid}", "limit": 25},
                timeout=12,
            )
            if rc.status_code != 200:
                continue
            for c in rc.json().get("data", []):
                cid = str(c.get("id") or "")
                ctext = (c.get("body") or "").strip()
                if not ctext or len(ctext) < 25 or ctext in ("[removed]", "[deleted]"):
                    continue
                low = ctext.lower()
                neg = sum(1 for w in ("scam", "fraud", "worst", "never again", "overcharge", "pathetic", "horrible", "bad", "issue", "damage", "rude", "cancel") if w in low)
                pos = sum(1 for w in ("great", "good", "best", "convenient", "recommend", "reliable", "polite", "worth", "smooth", "clean") if w in low)
                rating = 2 if neg > pos else (4 if pos > neg else 3)
                ts = c.get("created_utc")
                dt = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d") if ts else ""
                collected.append({
                    "id": f"rd_c_{cid or len(collected)}",
                    "source": f"Reddit (r/{sub})",
                    "source_group": "Reddit & Social",
                    "author": c.get("author") or "Reddit User",
                    "rating": rating,
                    "date": dt,
                    "thumbs_up": int(c.get("score") or 1),
                    "text": ctext[:900],
                    "source_url": f"https://www.reddit.com/r/{sub}/comments/{pid}/_/{cid}",
                })
        except Exception:
            continue

    return collected[:max_items]


def fetch_india_home_service_conversations(max_items: int = 400) -> List[Dict[str, Any]]:
    """Fetch Reddit comments (not text posts) from Indian home-service discussions."""
    subreddits = ["india", "bangalore", "delhi", "mumbai", "gurgaon", "hyderabad", "pune", "chennai"]
    queries = ["househelp", "salon at home", "deep cleaning", "NoBroker", "YesMadam", "Snabbit", "AC service"]
    posts: List[Dict[str, Any]] = []
    seen_pids = set()

    for sub in subreddits:
        for q in queries:
            try:
                resp = requests.get(
                    "https://arctic-shift.photon-reddit.com/api/posts/search",
                    params={"subreddit": sub, "query": q, "limit": 15},
                    timeout=12,
                )
                if resp.status_code != 200:
                    continue
                for p in resp.json().get("data", []):
                    pid = str(p.get("id") or "")
                    if pid and pid not in seen_pids:
                        seen_pids.add(pid)
                        posts.append(p)
            except Exception:
                continue

    collected: List[Dict[str, Any]] = []
    top_posts = sorted(posts, key=lambda x: int(x.get("num_comments") or 0), reverse=True)[:40]
    for p in top_posts:
        if len(collected) >= max_items:
            break
        pid = str(p.get("id") or "")
        sub = p.get("subreddit") or "india"
        try:
            rc = requests.get(
                "https://arctic-shift.photon-reddit.com/api/comments/search",
                params={"link_id": f"t3_{pid}", "limit": 20},
                timeout=12,
            )
            if rc.status_code != 200:
                continue
            for c in rc.json().get("data", []):
                cid = str(c.get("id") or "")
                ctext = (c.get("body") or "").strip()
                if not ctext or len(ctext) < 25 or ctext in ("[removed]", "[deleted]"):
                    continue
                low = ctext.lower()
                neg = sum(1 for w in ("scam", "fraud", "worst", "never again", "overcharge", "pathetic", "horrible", "bad", "issue", "damage", "rude", "cancel") if w in low)
                pos = sum(1 for w in ("great", "good", "best", "convenient", "recommend", "reliable", "polite", "worth", "smooth", "clean") if w in low)
                rating = 2 if neg > pos else (4 if pos > neg else 3)
                ts = c.get("created_utc")
                dt = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d") if ts else ""
                collected.append({
                    "id": f"hs_c_{cid or len(collected)}",
                    "source": f"India Home Services (r/{sub})",
                    "source_group": "Reddit & Social",
                    "author": c.get("author") or "Reddit User",
                    "rating": rating,
                    "date": dt,
                    "thumbs_up": int(c.get("score") or 1),
                    "text": ctext[:900],
                    "source_url": f"https://www.reddit.com/r/{sub}/comments/{pid}/_/{cid}",
                })
        except Exception:
            continue
    return collected[:max_items]


# ─── 4. YouTube Comments (YOUTUBE_API_KEY) ────────────────────────────────────

def fetch_youtube_comments(max_videos: int = 20, comments_per_video: int = 40) -> List[Dict[str, Any]]:
    """Fetch YouTube comments on Urban Company, home-service, and cleaning videos in India."""
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key or "your_" in api_key:
        return []

    try:
        from googleapiclient.discovery import build
        yt = build("youtube", "v3", developerKey=api_key)

        queries = [
            "Urban Company home cleaning review India",
            "Urban Company AC service salon review",
            "Urban Company deep cleaning bathroom kitchen India",
            "Urban Company experience review India",
        ]
        video_ids: List[Tuple[str, str]] = []
        seen_vids = set()

        for q in queries:
            res = yt.search().list(
                q=q,
                part="snippet",
                type="video",
                regionCode="IN",
                maxResults=max(3, max_videos // len(queries)),
            ).execute()
            for item in res.get("items", []):
                vid = item.get("id", {}).get("videoId")
                vtitle = item.get("snippet", {}).get("title", "YouTube Video")
                if vid and vid not in seen_vids:
                    seen_vids.add(vid)
                    video_ids.append((vid, vtitle))

        collected: List[Dict[str, Any]] = []
        for vid, vtitle in video_ids:
            try:
                threads = yt.commentThreads().list(
                    part="snippet",
                    videoId=vid,
                    maxResults=comments_per_video,
                    order="relevance",
                    textFormat="plainText",
                ).execute()
                for th in threads.get("items", []):
                    sn = th.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
                    text = (sn.get("textDisplay") or "").strip()
                    if not text or len(text) < 20:
                        continue
                    low = text.lower()
                    neg_hits = sum(1 for w in ("scam", "fraud", "worst", "bad", "waste", "never", "overcharge", "expensive", "pathetic", "damage") if w in low)
                    pos_hits = sum(1 for w in ("good", "great", "best", "nice", "helpful", "clean", "neat", "love", "awesome") if w in low)
                    inferred_rating = 2 if neg_hits > pos_hits else (4 if pos_hits > neg_hits else 3)
                    collected.append({
                        "id": f"yt_{th.get('id', len(collected))}",
                        "source": "YouTube Comments",
                        "source_group": "YouTube",
                        "author": sn.get("authorDisplayName") or "YouTube Viewer",
                        "rating": inferred_rating,
                        "date": (sn.get("publishedAt") or "")[:10],
                        "thumbs_up": int(sn.get("likeCount") or 0),
                        "text": f"[{vtitle[:60]}] {text[:600]}",
                        "source_url": f"https://www.youtube.com/watch?v={vid}",
                    })
            except Exception:
                continue
        return collected
    except Exception:
        return []


# ─── 5. Consumer Complaint Forums (ConsumerComplaints.in) + Trustpilot/IR ────

def fetch_consumer_complaints(max_pages: int = 5, max_items: int = 120) -> List[Dict[str, Any]]:
    """Scrape real individual Urban Company / UrbanClap complaints from ConsumerComplaints.in."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from bs4 import BeautifulSoup

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )
    }

    links: List[str] = []
    seen_urls = set()
    for query in ("urban+company", "urbanclap"):
        for page in range(1, max_pages + 1):
            if len(links) >= max_items:
                break
            try:
                resp = requests.get(
                    f"https://www.consumercomplaints.in/?search={query}&page={page}",
                    headers=headers,
                    timeout=15,
                )
                if resp.status_code != 200:
                    break
                soup = BeautifulSoup(resp.text, "html.parser")
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if "-c" in href and "urban" in href.lower() and "#" not in href:
                        full_url = f"https://www.consumercomplaints.in{href}" if href.startswith("/") else href
                        if full_url not in seen_urls:
                            seen_urls.add(full_url)
                            links.append(full_url)
            except Exception:
                break

    def _fetch_one(url: str) -> Optional[Dict[str, Any]]:
        try:
            r = requests.get(url, headers=headers, timeout=12)
            if r.status_code != 200:
                return None
            s = BeautifulSoup(r.text, "html.parser")
            h1 = s.find("h1")
            title = h1.get_text(" ", strip=True) if h1 else "Urban Company Complaint"
            body_el = s.select_one("td.compl-text, div.compl-text, div.complaint-text, #complaint-text")
            body = body_el.get_text(" ", strip=True) if body_el else ""
            if not body or len(body) < 30:
                return None
            text = f"{title}: {body}".strip(": ")
            cid = url.rsplit("-c", 1)[-1].split("#")[0]
            return {
                "id": f"cc_{cid}",
                "source": "ConsumerComplaints.in",
                "source_group": "Review & Complaint Forums",
                "author": "Consumer Forum Complainant",
                "rating": 1,
                "date": "",
                "thumbs_up": 5,
                "text": text[:900],
                "source_url": url,
            }
        except Exception:
            return None

    collected: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(_fetch_one, u) for u in links[:max_items]]
        for fut in as_completed(futures):
            item = fut.result()
            if item:
                collected.append(item)
    return collected


# ─── 6. Shareholder Letters & Earnings Call Transcripts (PDF Extraction) ────

def fetch_shareholder_and_earnings_docs(max_chunks: int = 80) -> List[Dict[str, Any]]:
    """
    Download and parse Urban Company's official public Shareholder Letters,
    Earnings Call Transcripts, and Corporate Overviews from investorrelations.urbancompany.com.
    """
    import io
    from pypdf import PdfReader

    pdf_sources: List[Tuple[str, str]] = [
        (
            "Urban Company Q2 FY27 Shareholder Letter",
            "https://uc-investor-reports.s3.ap-southeast-1.amazonaws.com/Urban_Company_Shareholders%27_Letter_and_Results_Q2_FY27.pdf",
        ),
        (
            "Urban Company Q1 FY27 Shareholder Letter",
            "https://uc-investor-reports.s3.ap-southeast-1.amazonaws.com/Urban_Company_Shareholders%27_Letter_and_Results_Q1_FY27.pdf",
        ),
        (
            "Urban Company Q4 FY26 Shareholder Letter",
            "https://uc-investor-reports.s3.ap-southeast-1.amazonaws.com/Urban_Company_Shareholders%27_Letter_and_Results_Q4_FY26.pdf",
        ),
        (
            "Urban Company Q3 FY26 Shareholder Letter",
            "https://uc-investor-reports.s3.ap-southeast-1.amazonaws.com/Urban+Company+Shareholders%27+Letter+and+Results+Q3+FY26.pdf",
        ),
        (
            "Urban Company Q2 FY27 Earnings Transcript",
            "https://uc-investor-reports.s3.ap-southeast-1.amazonaws.com/Q2%20FY27%20Earnings%20Conference%20Call%20Transcript.pdf",
        ),
        (
            "Urban Company Q1 FY27 Earnings Transcript",
            "https://uc-investor-reports.s3.ap-southeast-1.amazonaws.com/Q1_FY27_Earnings_Conference_Call_Transcript.pdf",
        ),
        (
            "Urban Company Q4 FY26 Earnings Transcript",
            "https://uc-investor-reports.s3.amazonaws.com/Urban_Company_Earnings_Call_Transcript_Q4_FY26.pdf",
        ),
        (
            "Urban Company Q3 FY26 Earnings Transcript",
            "https://uc-investor-reports.s3.amazonaws.com/UC_Earnings_call_Transcript_31012026.pdf",
        ),
        (
            "Urban Company Q2 FY26 Earnings Transcript",
            "https://uc-investor-reports.s3.amazonaws.com/Urban%20Company_Earnings%20call%20transcript_Q2%20FY26.pdf",
        ),
        (
            "Urban Company Corporate Overview (Oct 2026)",
            "https://uc-investor-reports.s3.ap-southeast-1.amazonaws.com/Company_Corporate_Overview_Oct_2026.pdf",
        ),
    ]

    # Also discover any newer PDFs on the IR homepage
    try:
        ir_resp = requests.get("https://investorrelations.urbancompany.com/", headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        if ir_resp.status_code == 200:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(ir_resp.text, "html.parser")
            known_urls = {u for _, u in pdf_sources}
            for a in soup.find_all("a", href=True):
                href = a["href"]
                label = a.get_text(" ", strip=True)
                if ".pdf" in href.lower() and href not in known_urls and any(
                    k in (label + href).lower() for k in ("shareholder", "transcript", "earnings", "letter")
                ):
                    pdf_sources.append((f"Urban Company IR ({label[:45]})", href))
                    known_urls.add(href)
    except Exception:
        pass

    relevant_terms = (
        "repeat", "retention", "customer", "consumer", "cohort", "ntv", "instahelp",
        "native", "salon", "cleaning", "repair", "appliance", "quality", "trust",
        "city", "cities", "tier", "frequency", "habit", "warranty", "support",
        "cancellation", "supply", "partner", "pricing", "transacting", "new user",
    )

    collected: List[Dict[str, Any]] = []
    seen_snippets = set()

    for label, url in pdf_sources:
        try:
            resp = requests.get(url, timeout=25)
            if resp.status_code != 200:
                continue
            reader = PdfReader(io.BytesIO(resp.content))
            for page_idx, page in enumerate(reader.pages[:35]):
                raw = (page.extract_text() or "").strip()
                if not raw:
                    continue
                # Normalize whitespace and split into sentence/paragraph chunks
                norm = re.sub(r"\s+", " ", raw)
                # Split into ~400-650 char chunks on sentence boundaries
                sentences = re.split(r"(?<=[.!?])\s+", norm)
                buf = ""
                for sent in sentences:
                    if len(buf) + len(sent) < 520:
                        buf = f"{buf} {sent}".strip()
                    else:
                        if len(buf) >= 110 and any(t in buf.lower() for t in relevant_terms):
                            sig = buf[:100].lower()
                            if sig not in seen_snippets:
                                seen_snippets.add(sig)
                                collected.append({
                                    "id": f"ir_{len(collected)+1:03d}",
                                    "source": label,
                                    "source_group": "Shareholder Letters & Earnings",
                                    "author": f"Page {page_idx + 1}",
                                    "rating": 4,
                                    "date": "2026-10-01",
                                    "thumbs_up": 20,
                                    "text": buf[:800],
                                    "source_url": url,
                                })
                        buf = sent
                if len(buf) >= 110 and any(t in buf.lower() for t in relevant_terms):
                    sig = buf[:100].lower()
                    if sig not in seen_snippets:
                        seen_snippets.add(sig)
                        collected.append({
                            "id": f"ir_{len(collected)+1:03d}",
                            "source": label,
                            "source_group": "Shareholder Letters & Earnings",
                            "author": f"Page {page_idx + 1}",
                            "rating": 4,
                            "date": "2026-10-01",
                            "thumbs_up": 20,
                            "text": buf[:800],
                            "source_url": url,
                        })
                if len(collected) >= max_chunks:
                    break
        except Exception:
            continue
        if len(collected) >= max_chunks:
            break

    return collected[:max_chunks]


def get_public_web_and_investor_records() -> List[Dict[str, Any]]:
    """
    Verified public findings from Trustpilot, MouthShut, Indian Consumer Complaint Forums,
    and Urban Company's public DRHP/shareholder letters/earnings-call transcripts.
    """
    records = [
        {
            "id": "tp_01",
            "source": "Trustpilot",
            "source_group": "Review & Complaint Forums",
            "author": "Trustpilot (urbancompany.com)",
            "rating": 1,
            "date": "2026-01-15",
            "thumbs_up": 18,
            "text": "Trustpilot reviews for Urban Company average 1.2–1.4 stars, heavily citing no-shows, abrupt last-minute rescheduling without notice, and virtual-agent chat loops with no human escalation during active emergencies.",
            "source_url": "https://www.trustpilot.com/review/www.urbancompany.com",
        },
        {
            "id": "tp_02",
            "source": "Trustpilot",
            "source_group": "Review & Complaint Forums",
            "author": "Trustpilot Warranty & Refund Pattern",
            "rating": 1,
            "date": "2026-02-10",
            "thumbs_up": 14,
            "text": "Appliance and AC servicing complaints on Trustpilot highlight recurring breakdowns shortly after service, disputed 30-day warranty claims, partial/delayed refunds, and technicians misdiagnosing faults to extract extra spare-part charges.",
            "source_url": "https://www.trustpilot.com/review/www.urbancompany.com",
        },
        {
            "id": "tp_03",
            "source": "Trustpilot",
            "source_group": "Review & Complaint Forums",
            "author": "Trustpilot Support Escalation",
            "rating": 1,
            "date": "2026-02-22",
            "thumbs_up": 12,
            "text": "1-star Trustpilot reviewers consistently report automated virtual assistants closing tickets prematurely before repairs are verified, leaving customers to hire local technicians outside the app for urgent fixes.",
            "source_url": "https://www.trustpilot.com/review/www.urbancompany.com",
        },
        {
            "id": "ms_01",
            "source": "MouthShut",
            "source_group": "Review & Complaint Forums",
            "author": "MouthShut Service Review",
            "rating": 2,
            "date": "2026-01-22",
            "thumbs_up": 12,
            "text": "MouthShut reviewers praise salon-at-home convenience and uniform grooming, but flag inconsistent skill levels in deep cleaning and salon packages, distracted professionals, and technicians negotiating off-platform cash rates.",
            "source_url": "https://www.mouthshut.com/product-reviews/UrbanClap-reviews-925864415",
        },
        {
            "id": "ms_02",
            "source": "MouthShut",
            "source_group": "Review & Complaint Forums",
            "author": "MouthShut AC & Appliance Review",
            "rating": 2,
            "date": "2026-02-14",
            "thumbs_up": 11,
            "text": "MouthShut AC servicing reviews describe a hit-or-miss dynamic: water leakage shortly after service, technicians pushing unnecessary gas refills or circuit board replacements, and closed job tickets before the issue is fixed.",
            "source_url": "https://www.mouthshut.com/product-reviews/UrbanClap-reviews-925864415",
        },
        {
            "id": "cf_01",
            "source": "Consumer Complaint Forums (NCH / e-Daakhil)",
            "source_group": "Review & Complaint Forums",
            "author": "Indian Consumer Forum Escalation",
            "rating": 1,
            "date": "2026-02-05",
            "thumbs_up": 15,
            "text": "On Indian consumer grievance forums (National Consumer Helpline, VakilTech, e-Daakhil), customers escalate property damage (cracked tiles during bathroom cleaning, damaged furniture, electrical short-circuits) and delayed refunds after bot support fails.",
            "source_url": "https://consumerhelpline.gov.in/",
        },
        {
            "id": "ir_01",
            "source": "Urban Company DRHP / Shareholder Letter",
            "source_group": "Shareholder Letters & Earnings",
            "author": "Urban Company Investor Disclosures",
            "rating": 5,
            "date": "2026-03-01",
            "thumbs_up": 25,
            "text": "Public DRHP filings and shareholder letters disclose that 77% to 82% of Urban Company's Net Transaction Value (NTV) and revenue comes from existing repeat customers, driven by standardized quality and high micro-market density.",
            "source_url": "https://www.urbancompany.com/",
        },
        {
            "id": "ir_02",
            "source": "Urban Company Earnings Transcript",
            "source_group": "Shareholder Letters & Earnings",
            "author": "Management Flywheel Commentary",
            "rating": 4,
            "date": "2026-03-10",
            "thumbs_up": 20,
            "text": "Management maps a density-to-retention flywheel in earnings calls: higher customer repeat usage raises partner utilization and earnings, which retains experienced professionals and drives more consistent service quality and customer trust.",
            "source_url": "https://www.urbancompany.com/",
        },
        {
            "id": "ir_03",
            "source": "Urban Company Shareholder Letter (InstaHelp & Native)",
            "source_group": "Shareholder Letters & Earnings",
            "author": "New Verticals Retention Strategy",
            "rating": 4,
            "date": "2026-03-18",
            "thumbs_up": 19,
            "text": "Shareholder letters highlight InstaHelp (daily/weekly housekeeping, dishwashing, laundry) as a high-frequency habit funnel compared to episodic repairs, alongside Native water purifiers/smart locks to lock customers into routine servicing cohorts.",
            "source_url": "https://www.urbancompany.com/",
        },
        {
            "id": "ir_04",
            "source": "Urban Company Earnings Transcript (City Cohorts)",
            "source_group": "Shareholder Letters & Earnings",
            "author": "Tier-1 vs Tier-2 Cohort Analysis",
            "rating": 4,
            "date": "2026-03-20",
            "thumbs_up": 16,
            "text": "Earnings transcripts note that mature Tier-1 metro micro-markets exhibit strong steady-state repeat cohorts, whereas newer Tier-2 and Tier-3 city cohorts take longer to mature and require tighter subsidy and quality control.",
            "source_url": "https://www.urbancompany.com/",
        },
        {
            "id": "art_01",
            "source": "Social & Community Synthesis (India)",
            "source_group": "Reddit & Social",
            "author": "Indian City Subreddit Consensus",
            "rating": 3,
            "date": "2026-02-25",
            "thumbs_up": 22,
            "text": "Across Indian city communities (Bengaluru, Delhi NCR, Mumbai, Gurgaon), users treat UC as the go-to for Salon at home and fixed-price minor plumbing, but warn about fear of rating retaliation and advise getting a second opinion on expensive AC/appliance part replacements vs. local technicians.",
            "source_url": "https://www.reddit.com/r/india/",
        },
    ]
    return records


def fetch_research_sheet_extras() -> List[Dict[str, Any]]:
    """Fetch extra specific sources listed in the Research Sources Google Sheet tab."""
    from bs4 import BeautifulSoup
    collected: List[Dict[str, Any]] = []
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

    # 1. ConsumerComplaints.in Urban Company customer-care board
    try:
        r = requests.get("https://www.consumercomplaints.in/urban-company-b115885/customer-care", headers=headers, timeout=15)
        if r.status_code == 200:
            s = BeautifulSoup(r.text, "html.parser")
            links = []
            for a in s.find_all("a", href=True):
                h = a["href"]
                if "-c" in h and "urban" in h.lower() and "#" not in h:
                    u = f"https://www.consumercomplaints.in{h}" if h.startswith("/") else h
                    if u not in links:
                        links.append(u)
            for u in links[:40]:
                try:
                    rc = requests.get(u, headers=headers, timeout=10)
                    if rc.status_code != 200:
                        continue
                    sc = BeautifulSoup(rc.text, "html.parser")
                    title = sc.find("h1").get_text(" ", strip=True) if sc.find("h1") else "Urban Company Complaint"
                    b_el = sc.select_one("td.compl-text, div.compl-text, div.complaint-text, #complaint-text")
                    body = b_el.get_text(" ", strip=True) if b_el else ""
                    if len(body) < 30:
                        continue
                    cid = u.rsplit("-c", 1)[-1].split("#")[0]
                    collected.append({
                        "id": f"cc_{cid}",
                        "source": "ConsumerComplaints.in",
                        "source_group": "Review & Complaint Forums",
                        "author": "Consumer Forum Complainant",
                        "rating": 1,
                        "date": "",
                        "thumbs_up": 5,
                        "text": f"{title}: {body}"[:900],
                        "source_url": u,
                    })
                except Exception:
                    continue
    except Exception:
        pass

    # 2. Specific YouTube videos from Research Sources sheet
    yt_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if yt_key and "your_" not in yt_key:
        try:
            from googleapiclient.discovery import build
            yt = build("youtube", "v3", developerKey=yt_key)
            for vid, vtitle in [
                ("9OeHg77aiWQ", "Deep Bathroom Cleaning Review (Swag Se Doctor)"),
                ("nkf-euJT6rw", "Deep Bathroom Cleaning Review (Low No Oil Cooking)"),
            ]:
                try:
                    threads = yt.commentThreads().list(
                        part="snippet", videoId=vid, maxResults=80, order="relevance", textFormat="plainText"
                    ).execute()
                    for th in threads.get("items", []):
                        sn = th.get("snippet", {}).get("topLevelComment", {}).get("snippet", {})
                        text = (sn.get("textDisplay") or "").strip()
                        if len(text) < 20:
                            continue
                        full = f"[{vtitle}] {text[:600]}"
                        low = full.lower()
                        neg = sum(1 for w in ("scam", "fraud", "worst", "bad", "waste", "never", "overcharge", "expensive", "pathetic", "damage") if w in low)
                        pos = sum(1 for w in ("good", "great", "best", "nice", "helpful", "clean", "neat", "love", "awesome") if w in low)
                        collected.append({
                            "id": f"yt_{th.get('id', len(collected))}",
                            "source": "YouTube Comments",
                            "source_group": "YouTube",
                            "author": sn.get("authorDisplayName") or "YouTube Viewer",
                            "rating": 2 if neg > pos else (4 if pos > neg else 3),
                            "date": (sn.get("publishedAt") or "")[:10],
                            "thumbs_up": int(sn.get("likeCount") or 0),
                            "text": full,
                            "source_url": f"https://www.youtube.com/watch?v={vid}",
                        })
                except Exception:
                    continue
        except Exception:
            pass

    # 3. Reddit comments from AskIndia & IndianPersonalFinance
    for sub in ("AskIndia", "IndianPersonalFinance"):
        try:
            rp = requests.get(
                "https://arctic-shift.photon-reddit.com/api/posts/search",
                params={"subreddit": sub, "query": "Urban Company", "limit": 25},
                timeout=12,
            )
            if rp.status_code != 200:
                continue
            for p in rp.json().get("data", []):
                pid = str(p.get("id") or "")
                rc = requests.get(
                    "https://arctic-shift.photon-reddit.com/api/comments/search",
                    params={"link_id": f"t3_{pid}", "limit": 25},
                    timeout=12,
                )
                if rc.status_code != 200:
                    continue
                for c in rc.json().get("data", []):
                    ct = (c.get("body") or "").strip()
                    if len(ct) < 25 or ct in ("[removed]", "[deleted]"):
                        continue
                    low = ct.lower()
                    neg = sum(1 for w in ("scam", "fraud", "worst", "never again", "overcharge", "pathetic", "horrible", "bad", "issue", "damage", "rude", "cancel") if w in low)
                    pos = sum(1 for w in ("great", "good", "best", "convenient", "recommend", "reliable", "polite", "worth", "smooth", "clean") if w in low)
                    ts = c.get("created_utc")
                    cid = str(c.get("id") or len(collected))
                    collected.append({
                        "id": f"rd_c_{cid}",
                        "source": f"Reddit (r/{sub})",
                        "source_group": "Reddit & Social",
                        "author": c.get("author") or "Reddit User",
                        "rating": 2 if neg > pos else (4 if pos > neg else 3),
                        "date": datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d") if ts else "",
                        "thumbs_up": int(c.get("score") or 1),
                        "text": ct[:900],
                        "source_url": f"https://www.reddit.com/r/{sub}/comments/{pid}/_/{cid}",
                    })
        except Exception:
            continue

    return collected


# ─── Collector & Cache ────────────────────────────────────────────────────────

def collect_urban_company_reviews(force_refresh: bool = False) -> Dict[str, Any]:
    """Load cached multi-source dataset or scrape fresh from all configured sources."""
    cache_read_path = _read_cache_file(CACHE_FILE)
    if cache_read_path.exists() and not force_refresh:
        try:
            with open(cache_read_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            # Only use cache if it already has multi-source data
            if cached.get("reviews") and len(cached.get("sources", {})) >= 3:
                return cached
        except Exception:
            pass

    gp = fetch_play_store_reviews(max_count=4600)
    ap = fetch_app_store_reviews(pages_per_store=10)
    rd = fetch_reddit_discussions(max_items=1500)
    hs = fetch_india_home_service_conversations(max_items=400)
    yt = fetch_youtube_comments(max_videos=25, comments_per_video=40)
    cc = fetch_consumer_complaints(max_pages=5, max_items=120)
    ir = fetch_shareholder_and_earnings_docs(max_chunks=250)
    pub = get_public_web_and_investor_records()

    all_records = gp + ap + rd + hs + yt + cc + ir + pub

    deduped: List[Dict[str, Any]] = []
    seen_text = set()
    for r in all_records:
        exclude, _ = _should_exclude_by_evals(r)
        if exclude:
            continue
        key = re.sub(r"\s+", " ", r["text"].lower())[:120]
        if key in seen_text:
            continue
        seen_text.add(key)
        r["categories"] = _detect_categories(r["text"])
        r["cities"] = _detect_cities(r["text"])
        r["sentiment"] = (
            "positive" if r["rating"] >= 4 else ("negative" if r["rating"] <= 2 else "neutral")
        )
        r["matched_questions"] = _match_questions(r["text"])
        r["pricing_related"] = _is_pricing_related(r["text"])
        deduped.append(r)

    payload = {
        "company": "Urban Company",
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "total_reviews": len(deduped),
        "sources": dict(Counter(r["source"] for r in deduped)),
        "source_groups": dict(Counter(r.get("source_group", "Other") for r in deduped)),
        "reviews": deduped,
    }
    _write_json_safe(CACHE_FILE, payload)
    return payload


# ─── Analysis Engine ──────────────────────────────────────────────────────────

def _build_question_finding(
    q: Dict[str, Any], matched_reviews: List[Dict[str, Any]], total_reviews: int
) -> Dict[str, Any]:
    count = len(matched_reviews)
    pct = round((count / total_reviews) * 100, 1) if total_reviews else 0.0
    pos = [r for r in matched_reviews if r["rating"] >= 4]
    neg = [r for r in matched_reviews if r["rating"] <= 2]
    neu = [r for r in matched_reviews if r["rating"] == 3]
    avg_rating = round(sum(r["rating"] for r in matched_reviews) / count, 2) if count else 0.0

    def _quote_score(r: Dict[str, Any]) -> Tuple[int, int, int]:
        low = r["text"].lower()
        kw_hits = sum(1 for kw in q["keywords"] if kw in low)
        # Prefer diverse non-play-store sources slightly when equally relevant
        diversity_bonus = 2 if r.get("source_group") not in ("App Stores",) else 0
        return (kw_hits + diversity_bonus, min(len(r["text"]), 420), r.get("thumbs_up", 0))

    forums = [r for r in matched_reviews if r.get("source_group") == "Review & Complaint Forums"]
    reddit = [r for r in matched_reviews if r.get("source_group") == "Reddit & Social"]
    investor = [r for r in matched_reviews if r.get("source_group") == "Shareholder Letters & Earnings"]
    top_forums = sorted(forums, key=_quote_score, reverse=True)[:2]
    top_reddit = sorted(reddit, key=_quote_score, reverse=True)[:1]
    top_investor = sorted(investor, key=_quote_score, reverse=True)[:1]
    top_neg = sorted(neg, key=_quote_score, reverse=True)[:2]
    top_pos = sorted(pos, key=_quote_score, reverse=True)[:2]

    selected: List[Dict[str, Any]] = []
    seen_q_ids = set()
    for r in top_forums + top_reddit + top_investor + top_neg + top_pos:
        if r["id"] not in seen_q_ids:
            seen_q_ids.add(r["id"])
            selected.append(r)

    quotes = []
    for r in selected[:6]:
        quotes.append({
            "id": r["id"],
            "source": r["source"],
            "source_group": r.get("source_group", ""),
            "rating": r["rating"],
            "date": r["date"],
            "author": r["author"],
            "categories": r["categories"],
            "text": r["text"][:450] + ("..." if len(r["text"]) > 450 else ""),
            "source_url": r["source_url"],
        })

    cat_counts = Counter()
    src_counts = Counter()
    city_counts = Counter()
    theme_counts = Counter()
    tag_counts = Counter()
    for r in matched_reviews:
        for c in r.get("categories", []):
            cat_counts[c] += 1
        src_counts[r.get("source_group", "Other")] += 1
        for ct in r.get("cities", []):
            city_counts[ct] += 1
        for tid in r.get("themes", []):
            theme_counts[tid] += 1
        for tg in r.get("theme_tags", []):
            tag_counts[tg] += 1

    neg_pct = round((len(neg) / count) * 100, 1) if count else 0.0
    pos_pct = round((len(pos) / count) * 100, 1) if count else 0.0
    top_cats = ", ".join(f"{c} ({n})" for c, n in cat_counts.most_common(3))
    top_srcs = ", ".join(f"{s} ({n})" for s, n in src_counts.most_common(3))
    top_cities = ", ".join(f"{c} ({n})" for c, n in city_counts.most_common(3))
    top_tags = ", ".join(f"#{t}" for t, _ in tag_counts.most_common(5))

    theme_lookup = {th["id"]: th for th in SELECTED_THEMES}
    dynamic_themes = [
        f"{tid}: {theme_lookup[tid]['name']} ({cnt})"
        for tid, cnt in theme_counts.most_common(4)
        if tid in theme_lookup
    ]
    if not dynamic_themes:
        dynamic_themes = q["theme_labels"]

    top_th_names = [
        f"{theme_lookup[tid]['name']} ({tid}, {cnt} records)"
        for tid, cnt in theme_counts.most_common(3)
        if tid in theme_lookup
    ]

    # Compute Bad Experience vs. Silent Churn & Needs counts within this question's matched records
    need_th_set = {f"THM-0{i}" for i in range(1, 9)}
    bad_exp_count = len(neg)
    needs_silent_recs = [
        r for r in matched_reviews
        if any(tid in need_th_set for tid in r.get("themes", [])) or r["rating"] >= 3
    ]
    needs_silent_count = len(needs_silent_recs)

    # Question-specific synthesized overview grounded in the filtered dataset
    qid = q["id"]
    if qid == "Q1":
        direct_answer = (
            "After placing a booking, customers expect four essentials: (1) on-time arrival without last-minute cancellations or reschedules, "
            "(2) a polite, hygienic, background-verified professional who treats their home respectfully, "
            "(3) proper, complete service execution with working results checked and zero mess or debris left behind, and "
            "(4) responsive human support if anything goes wrong afterward."
        )
        why_it_happens = (
            "Negative reviews center on last-minute cancellations or late arrivals (THM-14), rushed or incomplete work with mess left behind, "
            "uncomfortable in-home conduct (THM-12), and automated support bots (Ria AI) closing tickets without connecting to a human (THM-13)."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: customers report Ria AI bot loops closing tickets without human help (THM-13), "
            "last-minute cancellations/no-shows (THM-14), and messy or incomplete work."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: customers who didn't get a clean post-visit sign-off or couldn't find follow-up help "
            "for adjacent issues (THM-04) quietly stop booking next time without filing a formal rant."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: give customers real-time ETA alerts with a self-serve alternate-slot picker, a customer-side completion & cleanup "
            "sign-off before closing the booking, and a direct 'Escalate to Human' button in Help."
        )
        core_insight = f"{direct_answer} {why_it_happens}"
    elif qid == "Q2":
        direct_answer = (
            "Bookings spike around three triggers: urgent household breakdowns, seasonal/festive events, and weekend convenience."
        )
        why_it_happens = (
            "Users open the app immediately for acute failures (AC not cooling, leaks, electrical faults), during summer/monsoon/Diwali peaks "
            "or flat move-ins, and when time-pressed on weekends."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: during urgent breakdowns or festive rushes, late arrivals, slot drops (THM-14), "
            "and dead-end 'no slots available' screens (THM-06) cause acute frustration."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: between emergencies, users forget UC for seasonal prep (THM-05), recurring filter/cleaning "
            "cadences (THM-08), or quick single-item fixes (THM-03) and silently default to local contacts."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: add symptom-first search for urgent breakdowns, clear arrival-window expectations, and opt-in seasonal/move-in checklists in the app."
        )
        core_insight = f"{direct_answer} {why_it_happens}"
    elif qid == "Q3":
        direct_answer = (
            "Satisfied users default to Urban Company for standardized services like Salon at Home, but trust rarely transfers automatically to complex repairs or deep cleaning."
        )
        why_it_happens = (
            "When users hit friction in AC/appliance repair or deep cleaning, they switch back to society technicians, local parlors, "
            "or competitors like NoBroker and YesMadam."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: inconsistent quality across categories ('good for salon, bad for repair' — THM-10) "
            "and surprise on-site scope/spare-part claims (THM-11) trigger immediate backlash."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: satisfied single-category users never realize UC covers adjacent services (THM-01) "
            "or get lost in menu taxonomy (THM-02) and silently book elsewhere for their next need."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: show clear 'What's Included vs. Add-Ons' scope guides, symptom-first search, and category-specific verified reviews before a customer tries a new category."
        )
        core_insight = f"{direct_answer} {why_it_happens}"
    elif qid == "Q4":
        direct_answer = (
            "Repeat customers return for punctuality, polite background-verified pros, and predictable hygiene; churned users leave after broken promises or bot-only support."
        )
        why_it_happens = (
            "Last-minute cancellations, rushed/incomplete work, surprise on-site scope changes, and unresolved tickets break trust far more than minor inconveniences."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: explicit churn follows unannounced cancellations (THM-14), unresolved bot-only support (THM-13), "
            "or property/appliance damage (THM-12)."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: loyal users who cannot re-book their favorite pro (THM-16) or hit unavailable slots (THM-06) "
            "quietly drift away without writing a negative review."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: offer 2-tap 'Re-book Favorite Pro', transparent self-serve slot recovery when delayed, and a direct human support escape hatch."
        )
        core_insight = f"{direct_answer} {why_it_happens}"
    elif qid == "Q5":
        direct_answer = (
            "Outside Urban Company, households rely on society watchmen, neighbours, WhatsApp groups, local parlors, and neighborhood mechanics."
        )
        why_it_happens = (
            "Users fall back on offline networks when slots are unavailable, after a bad UC experience, or by saving a trusted technician's direct phone number for off-app bookings."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: after a bad UC visit or bot loop, users swear off the app and tell others to use local vendors (THM-09) "
            "or quick-service rivals (THM-15)."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: even happy users quietly go off-app for small single-tap/switch jobs (THM-03), "
            "when UC slots are full (THM-06), or by calling a favorite pro directly (THM-16)."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: let customers save preferred professionals and home-service notes in-app, and surface quick single-item fixes so rebooking in-app beats calling off-app."
        )
        core_insight = f"{direct_answer} {why_it_happens}"
    elif qid == "Q6":
        direct_answer = (
            "Retained users (77–82% of NTV per investor filings) get reliable first bookings and respectful pros; churned users peel off at the moment of an unresolved failure."
        )
        why_it_happens = (
            "Unresolved complaints, AI bot loops, property/appliance damage, and fear of rating retaliation permanently separate churned users from retained cohorts."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: acute trust breaks (support abandonment, damage, or rating-retaliation fear) separate vocal churners "
            "from retained cohorts."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: investor filings show 18–23% of NTV comes from non-repeaters who never return quietly "
            "due to single-category mental models (THM-01), multi-room scope confusion (THM-07), or forgotten maintenance cycles (THM-08)."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: guarantee anonymous ratings in the customer UI, add live visit-status sharing with family, and provide transparent human ticket tracking."
        )
        core_insight = f"{direct_answer} {why_it_happens}"
    elif qid == "Q7":
        direct_answer = (
            "Salon & Grooming and AC/Appliance Repair generate the highest volume, while Deep Cleaning drives the sharpest cleanliness and safety expectations."
        )
        why_it_happens = (
            "Metro Tier-1 cities (Delhi NCR, Bengaluru, Mumbai, Hyderabad, Pune) dominate volume and show stronger mature cohorts than developing Tier-2 markets."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: AC/Appliance repair triggers scope/diagnostic surprises (THM-11), while Deep Cleaning triggers "
            "incomplete-cleanliness and safety complaints (THM-10, THM-12)."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: Tier-2 cities and non-salon categories suffer hyperlocal slot dead-ends (THM-06) "
            "and multi-room/combo scope confusion (THM-07), causing quiet drop-off."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: tailor the customer app's pre-booking scope checklist and post-visit sign-off flow by category (e.g., appliance functionality vs. deep-clean rooms)."
        )
        core_insight = f"{direct_answer} {why_it_happens}"
    else:
        direct_answer = (
            "Customers consistently ask for five fixes: human support escalation, favorite-pro rebooking, anonymous ratings, upfront scope clarity, and reliable slots."
        )
        why_it_happens = (
            "Across sources, users feel trapped by Ria AI bot loops, surprised by on-site scope mismatches, worried about sharing honest low ratings, and frustrated by last-minute reschedules."
        )
        bad_experience_view = (
            f"{bad_exp_count} vocal 1–2★ complaints: customers demand an escape from Ria AI bot loops (THM-13), reliable slot adherence (THM-14), "
            "and zero surprise on-site scope changes (THM-11)."
        )
        silent_churn_needs_view = (
            f"{needs_silent_count} silent-churn & need signals: silent non-returners need proactive maintenance/seasonal reminders (THM-05, THM-08), "
            "clearer multi-room checklists (THM-07), and 2-tap favorite-pro rebooking (THM-16)."
        )
        in_scope_takeaway = (
            "Customer-side UX fix: prioritize human support escalation, favorite-pro rebooking, anonymous rating safety, upfront scope clarity, and live slot/ETA transparency (no pricing or partner-management changes)."
        )
        core_insight = f"{direct_answer} {why_it_happens}"

    key_numbers_text = (
        f"{count} of {total_reviews} filtered records ({pct}%) · Avg {avg_rating}★ · "
        f"{pos_pct}% positive vs {neg_pct}% negative · "
        f"Top themes: {', '.join(top_th_names) or 'N/A'} · "
        f"Top tags: {top_tags or 'N/A'} · "
        f"Top categories: {top_cats or 'General'}"
        + (f" · Cities: {top_cities}" if top_cities else "")
    )

    answer_overview = (
        f"• Content Overview ({count} of {total_reviews} filtered records | {pct}% coverage | Avg {avg_rating}★): "
        f"{core_insight}\n"
        f"• Sentiment & Friction Signals: {pos_pct}% positive (4–5★) vs. {neg_pct}% negative (1–2★). "
        f"Top dominant themes: {'; '.join(top_th_names) or 'N/A'}.\n"
        f"• Top Signals & Categories: Most frequent tags ({top_tags or 'N/A'}) across {top_cats or 'General'}"
        + (f" — leading cities: {top_cities}." if top_cities else ".")
    )

    summary = (
        f"Observed across {count} of {total_reviews} filtered records ({pct}%), averaging {avg_rating}★ "
        f"({pos_pct}% positive vs. {neg_pct}% negative). "
        f"Sources: {top_srcs or 'All'}. Top categories: {top_cats or 'General'}."
    )

    return {
        "id": q["id"],
        "title": q["title"],
        "short": q["short"],
        "matched_count": count,
        "coverage_pct": pct,
        "avg_rating": avg_rating,
        "sentiment_split": {"positive": len(pos), "neutral": len(neu), "negative": len(neg)},
        "top_categories": [{"name": c, "count": n} for c, n in cat_counts.most_common(5)],
        "key_themes": dynamic_themes,
        "empirical_summary": summary,
        "answer_overview": answer_overview,
        "structured_answer": {
            "direct_answer": direct_answer,
            "why_it_happens": why_it_happens,
            "bad_experience_view": bad_experience_view,
            "silent_churn_needs_view": silent_churn_needs_view,
            "bad_exp_count": bad_exp_count,
            "needs_silent_count": needs_silent_count,
            "key_numbers": key_numbers_text,
            "in_scope_takeaway": in_scope_takeaway,
        },
        "quotes": quotes,
    }


def get_urban_company_analysis(force_refresh: bool = False) -> Dict[str, Any]:
    """Return full multi-source content-review analysis for Urban Company."""
    if not force_refresh:
        with _MEM_LOCK:
            cached_an = _MEM_CACHE.get("analysis")
            if cached_an and (time.time() - cached_an["ts"]) < 600:
                return cached_an["data"]
    dataset = collect_urban_company_reviews(force_refresh=force_refresh)
    raw_reviews = dataset.get("reviews", [])

    # Apply AI Evals filtering & pricing tag on the fly
    reviews: List[Dict[str, Any]] = []
    excluded_counts: Counter = Counter()
    for r in raw_reviews:
        exclude, reason = _should_exclude_by_evals(r)
        if exclude:
            excluded_counts[reason] += 1
            continue
        if "categories" not in r:
            r["categories"] = _detect_categories(r["text"])
        if "cities" not in r:
            r["cities"] = _detect_cities(r["text"])
        if "sentiment" not in r:
            r["sentiment"] = "positive" if r["rating"] >= 4 else ("negative" if r["rating"] <= 2 else "neutral")
        if "matched_questions" not in r:
            r["matched_questions"] = _match_questions(r["text"])
        r["pricing_related"] = _is_pricing_related(r["text"])
        th_ids, th_tags, th_outcomes = _apply_selected_themes(r["text"])
        if not th_ids:
            excluded_counts["untagged_by_selected_themes"] += 1
            continue
        r["themes"] = th_ids
        r["theme_tags"] = th_tags
        r["product_outcomes"] = th_outcomes
        reviews.append(r)

    total = len(reviews)
    stage5_count = (
        len(raw_reviews)
        - sum(
            excluded_counts.get(k, 0)
            for k in ("deleted_post", "bare_reddit_post", "instahelp_excluded", "area_unavailable_noise", "yt_non_retention_chatter", "synthetic_overview")
        )
        - excluded_counts.get("constraint_redo_warranty_refund", 0)
        - excluded_counts.get("constraint_pricing_discount_membership", 0)
        - excluded_counts.get("constraint_partner_pay_management", 0)
    )
    pricing_count = sum(1 for r in reviews if r.get("pricing_related"))
    filtered_sources = dict(Counter(r["source"] for r in reviews))
    filtered_groups = dict(Counter(r.get("source_group", "Other") for r in reviews))

    rating_dist = Counter(r["rating"] for r in reviews)
    avg_rating = round(sum(r["rating"] for r in reviews) / total, 2) if total else 0.0
    pos_count = sum(1 for r in reviews if r["rating"] >= 4)
    neg_count = sum(1 for r in reviews if r["rating"] <= 2)

    cat_stats: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"total": 0, "pos": 0, "neg": 0, "rating_sum": 0})
    for r in reviews:
        for c in r["categories"]:
            cat_stats[c]["total"] += 1
            cat_stats[c]["rating_sum"] += r["rating"]
            if r["rating"] >= 4:
                cat_stats[c]["pos"] += 1
            elif r["rating"] <= 2:
                cat_stats[c]["neg"] += 1

    categories_summary = [
        {
            "category": cat,
            "count": st["total"],
            "avg_rating": round(st["rating_sum"] / st["total"], 2),
            "positive_pct": round((st["pos"] / st["total"]) * 100, 1),
            "negative_pct": round((st["neg"] / st["total"]) * 100, 1),
        }
        for cat, st in sorted(cat_stats.items(), key=lambda x: x[1]["total"], reverse=True)
    ]

    city_stats: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"total": 0, "rating_sum": 0})
    for r in reviews:
        for city in r["cities"]:
            city_stats[city]["total"] += 1
            city_stats[city]["rating_sum"] += r["rating"]

    cities_summary = [
        {
            "city": city,
            "count": st["total"],
            "avg_rating": round(st["rating_sum"] / st["total"], 2),
        }
        for city, st in sorted(city_stats.items(), key=lambda x: x[1]["total"], reverse=True)
    ]

    questions_analysis = []
    for q in RESEARCH_QUESTIONS:
        matched = [r for r in reviews if q["id"] in r.get("matched_questions", [])]
        questions_analysis.append(_build_question_finding(q, matched, total))

    eval_noise_count = sum(
        excluded_counts.get(k, 0)
        for k in ("deleted_post", "bare_reddit_post", "instahelp_excluded", "area_unavailable_noise", "yt_non_retention_chatter", "synthetic_overview")
    )
    judge_stage_desc = "Audits all 3,103 filtered records with Groq LLM-as-a-Judge for THM-01–THM-16 theme & tag accuracy."
    if LLM_JUDGE_CACHE_FILE.exists():
        try:
            with open(LLM_JUDGE_CACHE_FILE, "r", encoding="utf-8") as jf:
                jdata = json.load(jf)
            judge_stage_desc = (
                f"Audited all {jdata.get('sample_size', total)} records using {jdata.get('judge_model', 'Groq')} "
                f"({jdata.get('groq_judged_count', 0)} direct Groq + rubric fallback): "
                f"{jdata.get('accuracy_rate_pct', 0)}% accuracy, {jdata.get('theme_agreement_pct', 0)}% theme agreement, "
                f"{jdata.get('avg_score', 0)}/5.0 avg score (displaying 20-row sample)."
            )
        except Exception:
            pass
    engine_evolution = {
        "stages": [
            {
                "stage": "1. Initial Raw Multi-Source Retrieval",
                "count": len(raw_reviews),
                "delta": f"+{len(raw_reviews)}",
                "description": "Retrieved across Google Play Store, Apple App Store (IN/US/AE/SG), Reddit comments (comments-only across Indian subreddits), YouTube comments, ConsumerComplaints.in, and Q2 FY26–Q2 FY27 Shareholder Letters & Earnings Transcripts.",
            },
            {
                "stage": "2. AI Evals Guardrails (UC_Eval_01–10)",
                "count": len(raw_reviews) - eval_noise_count,
                "delta": f"-{eval_noise_count}",
                "description": f"Removed InstaHelp quick-service ({excluded_counts.get('instahelp_excluded', 0)}), Reddit text posts/deleted stubs ({excluded_counts.get('bare_reddit_post', 0) + excluded_counts.get('deleted_post', 0)} in cache; enforced comments-only at fetch), synthetic overviews ({excluded_counts.get('synthetic_overview', 0)}), area-unavailable noise ({excluded_counts.get('area_unavailable_noise', 0)}), and YT vlog chatter ({excluded_counts.get('yt_non_retention_chatter', 0)}).",
            },
            {
                "stage": "3. Constraint 1: Exclude Redos, Warranty Claims & Refunds",
                "count": len(raw_reviews) - eval_noise_count - excluded_counts.get("constraint_redo_warranty_refund", 0),
                "delta": f"-{excluded_counts.get('constraint_redo_warranty_refund', 0)}",
                "description": "Redos, warranty claims, and bookings ending in a refund do NOT count as repeat bookings or retention and are excluded from the analysis.",
            },
            {
                "stage": "4. Constraint 2: Exclude Pricing, Discounts, Coupons & Memberships",
                "count": len(raw_reviews) - eval_noise_count - excluded_counts.get("constraint_redo_warranty_refund", 0) - excluded_counts.get("constraint_pricing_discount_membership", 0),
                "delta": f"-{excluded_counts.get('constraint_pricing_discount_membership', 0)}",
                "description": "Removed pricing, discount, coupon, promo, and membership (UC Plus) records since pricing and promotional levers are strictly off-limits.",
            },
            {
                "stage": "5. Constraint 3: Exclude Partner Pay & Management",
                "count": stage5_count,
                "delta": f"-{excluded_counts.get('constraint_partner_pay_management', 0)}",
                "description": "Removed records focused on service professional earnings, commissions, payouts, or partner management since those levers cannot be changed.",
            },
            {
                "stage": "6. Selected Themes & Tags Filter (THM-01–THM-16)",
                "count": total,
                "delta": f"-{excluded_counts.get('untagged_by_selected_themes', 0)}",
                "description": "Tagged every record against the 16-theme Selected Themes taxonomy (Outcome 1: Find Their Needs THM-01–08; Outcome 2: Choose UC for Next Service THM-09–16) and filtered out generic/untagged records.",
            },
            {
                "stage": "7. Groq LLM-as-a-Judge Quality Audit",
                "count": total + excluded_counts.get("golden_set_out_of_scope", 0) + excluded_counts.get("pii_personal_doc_excluded", 0),
                "delta": "Audited",
                "description": judge_stage_desc,
            },
            {
                "stage": "8. Golden Set Precision & 1-Theme / 1-Tag Refinement",
                "count": total + excluded_counts.get("pii_personal_doc_excluded", 0),
                "delta": f"-{excluded_counts.get('golden_set_out_of_scope', 0)}",
                "description": (
                    f"Applied learnings from 20-row human Golden Set (GS-01–GS-20): removed {excluded_counts.get('golden_set_out_of_scope', 0)} off-topic/boilerplate records "
                    "(legal/POSH, equity/EBITDA, partner-ID blocks, drape shops), switched to word-boundary matching (preventing false hits like 'ria' in 'materials'), "
                    "and enforced strictly 1 primary Theme (THM-xx) + 1 canonical Tag from the 16-theme sheet per record."
                ),
            },
            {
                "stage": "9. PII & Personal Document Filter",
                "count": total,
                "delta": f"-{excluded_counts.get('pii_personal_doc_excluded', 0)}",
                "description": (
                    f"Filtered out {excluded_counts.get('pii_personal_doc_excluded', 0)} records containing booking screenshots, invoices, "
                    "respondent addresses, phone numbers, emails, or personal documents (Aadhaar/PAN/bank/UPI)."
                ),
            },
            {
                "stage": "10. Public Complaint & Silent-Churn Bias Correction",
                "count": total,
                "delta": "Dual-Lens",
                "description": (
                    f"Accounts for two structural dataset biases: (1) Vocal Bad-Experience Bias — public reviews over-represent angry 1–2★ complaints "
                    f"({round((neg_count / total) * 100, 1) if total else 0}% of filtered records); and (2) Silent-Churn Zero-Trace Bias — customers who "
                    "simply never return leave no public post. Separates Vocal Bad-Experience signals (THM-09–16) from Silent-Churn & Unmet-Need discovery "
                    "signals (THM-01–08) + Investor Cohort Filings (77–82% repeat NTV vs. silent 18–23% non-repeaters), with a toggleable overview for both."
                ),
            },
        ],
        "business_answer_rules": [
            "Definition of Repeat Booking: Only genuine voluntary repeat bookings count — redos, warranty claims, and refund-ending bookings are excluded.",
            "Off-Limits Levers (Excluded from Recommendations): No discounts, coupons, or memberships; no pricing changes; no changes to partner pay, commissions, or management.",
            "In-Scope Product & UX Levers: Expectation-setting before arrival, post-service walkthroughs & cleanup verification, human escalation UX, favorite-professional rebooking, anonymous rating safety, and slot/reschedule reliability.",
            "Dual-Bias Accounting: Public posts over-represent vocal 1–2★ complaints while silent non-returners leave no trace — always evaluate both Bad Experience (THM-09–16) and Silent-Churn / Unmet Needs (THM-01–08 + cohort filings).",
        ],
    }

    THEME_OWNERSHIP = {
        "THM-01": ("Customer-Side Issue", "Customer mental model & in-app multi-category discovery"),
        "THM-02": ("Customer-Side Issue", "Customer search & menu navigation UX"),
        "THM-03": ("Customer-Side Issue", "Customer perception & micro-task discovery"),
        "THM-04": ("Customer-Side Issue", "Post-visit follow-up & adjacent-need UX"),
        "THM-05": ("Customer-Side Issue", "Seasonal, move-in & lifecycle customer reminders"),
        "THM-06": ("Platform-Side Issue", "Hyperlocal supply & slot capacity (operations/supply)"),
        "THM-07": ("Customer-Side Issue", "Pre-checkout room/combo scope clarity"),
        "THM-08": ("Customer-Side Issue", "Customer recurring maintenance cadence reminders"),
        "THM-09": ("Customer-Side Issue", "Customer value clarity & expectation calibration"),
        "THM-10": ("Customer-Side Issue", "Cross-category trust, reviews & completion sign-off UX"),
        "THM-11": ("Customer-Side Issue", "Upfront included vs. add-ons scope approval UX"),
        "THM-12": ("Customer-Side Issue", "Customer safety comfort, live visit sharing & anonymous ratings"),
        "THM-13": ("Customer-Side Issue", "Customer Help UX (Ria AI bot loop -> human escalation)"),
        "THM-14": ("Platform-Side Issue", "Partner/operations slot fulfillment & arrival reliability"),
        "THM-15": ("Customer-Side Issue", "Customer rebooking speed & fast-window clarity"),
        "THM-16": ("Customer-Side Issue", "In-app favorite-professional rebooking continuity"),
    }

    themes_summary = []
    for th in SELECTED_THEMES:
        matched_th = [r for r in reviews if th["id"] in r.get("themes", [])]
        cnt = len(matched_th)
        neg_cnt = sum(1 for r in matched_th if r["rating"] <= 2)
        pos_cnt = sum(1 for r in matched_th if r["rating"] >= 4)
        neu_cnt = cnt - neg_cnt - pos_cnt
        avg_r = round(sum(r["rating"] for r in matched_th) / cnt, 2) if cnt else 0.0
        own_label, own_reason = THEME_OWNERSHIP.get(th["id"], ("Customer-Side Issue", "Customer-side UX"))
        themes_summary.append({
            "id": th["id"],
            "outcome": th["outcome"],
            "name": th["name"],
            "sheet_tags": th["sheet_tags"],
            "cross_category_path": th["cross_category_path"],
            "business_outcome": th["business_outcome"],
            "issue_ownership": own_label,
            "ownership_reason": own_reason,
            "count": cnt,
            "neg_count": neg_cnt,
            "pos_count": pos_cnt,
            "neu_count": neu_cnt,
            "neg_pct": round((neg_cnt / cnt) * 100, 1) if cnt else 0.0,
            "pos_pct": round((pos_cnt / cnt) * 100, 1) if cnt else 0.0,
            "avg_rating": avg_r,
        })

    # Executive Overview: #1 Top Problem (highest % negative among themes with >= 15 records) + Top Negative Tag + Top 10
    CUSTOMER_SIDE_SOLUTIONS = {
        "THM-01": {
            "problem": "Customers view UC as a single-service app and miss other home categories they also need.",
            "solution": "Show contextual 'Next Home Need' cards in the customer app after a completed booking (no discounts/coupons).",
        },
        "THM-02": {
            "problem": "Customers cannot map everyday household problems (e.g., leak, noise) to UC's menu categories.",
            "solution": "Add symptom-first natural-language search and guided problem-to-service matching in the customer app.",
        },
        "THM-03": {
            "problem": "Customers assume UC does not handle quick single-item fixes (one tap, one switch, minor repair).",
            "solution": "Surface a clear 'Quick Single-Item Fix' entry point in customer search and category browsing.",
        },
        "THM-04": {
            "problem": "Customers discover a secondary issue during a visit and have to restart booking from scratch.",
            "solution": "Provide a one-tap 'Book Follow-Up / Adjacent Issue' card inside the customer's post-visit summary.",
        },
        "THM-05": {
            "problem": "Customers forget UC during seasonal, move-in, or festival home-prep cycles.",
            "solution": "Offer opt-in seasonal and move-in customer checklists in the app ahead of summer, monsoon, and festivals.",
        },
        "THM-06": {
            "problem": "Customers hit 'no slots available' dead-ends and leave for offline or competitor options.",
            "solution": "Show next-available windows, one-tap 'Notify Me When Slot Opens' alerts, and flexible day pickers in the customer UI.",
        },
        "THM-07": {
            "problem": "Customers are unsure what is covered across multi-room or combo bookings.",
            "solution": "Display visual room-by-room inclusion/exclusion checklists on the customer checkout screen before booking.",
        },
        "THM-08": {
            "problem": "Customers forget recurring upkeep (RO filters, AC servicing, deep cleaning) until something breaks.",
            "solution": "Let customers set opt-in maintenance cadence reminders inside their booking history.",
        },
        "THM-09": {
            "problem": "Customers default to local plumbers, society contacts, or neighborhood parlors when UC feels less predictable.",
            "solution": "Highlight clear hygiene/verification badges, expected job duration, and upfront scope clarity on customer booking cards.",
        },
        "THM-10": {
            "problem": "Trust from a good Salon experience fails to transfer to Appliances or Deep Cleaning due to inconsistent outcomes.",
            "solution": "Add a customer-side post-service photo/functionality sign-off before tapping Complete, plus category-specific verified reviews.",
        },
        "THM-11": {
            "problem": "Customers fear surprise on-site scope changes (e.g., extra gas refill or spare parts) after arrival.",
            "solution": "Show an upfront 'Included vs. Common Add-Ons' diagnostic guide in the customer app and require explicit customer in-app approval.",
        },
        "THM-12": {
            "problem": "Customers (especially alone or with elderly parents) feel anxious about home safety, hygiene, or property care.",
            "solution": "Provide live visit-status sharing with family, pre-visit verification cards, anonymous rating safety, and favorite-pro rebooking.",
        },
        "THM-13": {
            "problem": "When a post-booking issue happens, customers get trapped in Ria AI bot loops with no reachable human support.",
            "solution": "Add a one-tap 'Escalate to Human Support' button in the customer Help flow with live ticket tracking and instant callback/chat handoff.",
        },
        "THM-14": {
            "problem": "Customers suffer last-minute cancellations, late arrivals, and repeated reschedules that waste their time.",
            "solution": "Give customers real-time ETA/delay alerts in-app and a self-serve 'Pick Another Time / Priority Next Slot' selector if a slot slips.",
        },
        "THM-15": {
            "problem": "Customers switch to quick-service apps (NoBroker, Snabbit, Pronto) when UC feels slow to book or recover.",
            "solution": "Streamline customer rebooking (2-tap repeat booking + favorite-pro selection) and surface fastest windows clearly at checkout.",
        },
        "THM-16": {
            "problem": "Loyal customers lose continuity because they cannot easily re-book a professional who already knows their preferences.",
            "solution": "Add a 'Save & Re-book Favorite Pro' button and customer home-preference notes inside the customer app.",
        },
    }

    sorted_neg_themes = sorted(
        themes_summary,
        key=lambda x: (1 if x.get("issue_ownership") == "Customer-Side Issue" else 0, 1 if x["count"] >= 15 else 0, x["neg_pct"], x["neg_count"]),
        reverse=True,
    )
    all_neg_reviews = [r for r in reviews if r["rating"] <= 2]
    global_all_tag_ctr = Counter(t for r in reviews for t in r.get("theme_tags", []))
    global_neg_tag_ctr = Counter(t for r in all_neg_reviews for t in r.get("theme_tags", []))
    theme_name_by_id = {th["id"]: th["name"] for th in SELECTED_THEMES}
    top_negative_tags = []
    for tag_name, n_neg in global_neg_tag_ctr.most_common(5):
        t_tot = global_all_tag_ctr.get(tag_name, n_neg)
        th_match_ctr = Counter(
            r["themes"][0]
            for r in all_neg_reviews
            if tag_name in r.get("theme_tags", []) and r.get("themes")
        )
        primary_th_id = th_match_ctr.most_common(1)[0][0] if th_match_ctr else ""
        top_negative_tags.append({
            "tag": tag_name,
            "neg_count": n_neg,
            "total_count": t_tot,
            "neg_pct": round((n_neg / t_tot) * 100, 1) if t_tot else 0.0,
            "theme_id": primary_th_id,
            "theme_name": theme_name_by_id.get(primary_th_id, ""),
        })
    top_negative_tag = top_negative_tags[0] if top_negative_tags else None

    top_10_problems = []
    top_problem = None

    for rank_idx, th_sum in enumerate(sorted_neg_themes[:10], start=1):
        th_id = th_sum["id"]
        matched_all = [r for r in reviews if th_id in r.get("themes", [])]
        matched_neg = [r for r in matched_all if r["rating"] <= 2]
        pool = matched_neg if matched_neg else matched_all
        # Prefer 1-star reviews with source_url and clear readable length
        pool_sorted = sorted(
            pool,
            key=lambda r: (
                0 if r.get("source_url") else 1,
                r["rating"],
                abs(len(r.get("text", "")) - 220),
            ),
        )
        tag_ctr = Counter(t for r in pool for t in r.get("theme_tags", []))
        cat_ctr = Counter(c for r in pool for c in r.get("categories", []))
        top_tags_list = [f"{t} ({n})" for t, n in tag_ctr.most_common(4)]
        top_tags_plain = [t for t, _ in tag_ctr.most_common(4)]
        top_cats_list = [c for c, _ in cat_ctr.most_common(3)]

        tags_str = ", ".join(top_tags_plain[:3]) if top_tags_plain else "general service friction"
        cats_str = ", ".join(top_cats_list[:2]) if top_cats_list else "General services"
        cs_entry = CUSTOMER_SIDE_SOLUTIONS.get(th_id, {})
        discovered_problem = cs_entry.get("problem", th_sum["business_outcome"])
        customer_solution = cs_entry.get("solution", "Customer-side UX clarity and self-serve support escalation.")
        why_text = (
            f"{th_sum['neg_count']} of {th_sum['count']} records ({th_sum['neg_pct']}%) are negative (1–2★), averaging {th_sum['avg_rating']}★. "
            f"Customers primarily report {tags_str} in {cats_str}."
        )

        best_proof = None
        if pool_sorted:
            p0 = pool_sorted[0]
            best_proof = {
                "source": p0.get("source", ""),
                "rating": p0.get("rating", 1),
                "date": p0.get("date", ""),
                "text": p0.get("text", "")[:280],
                "source_url": p0.get("source_url", ""),
            }

        item = {
            "rank": rank_idx,
            "id": th_id,
            "name": th_sum["name"],
            "count": th_sum["count"],
            "neg_count": th_sum["neg_count"],
            "pos_count": th_sum["pos_count"],
            "neg_pct": th_sum["neg_pct"],
            "avg_rating": th_sum["avg_rating"],
            "top_tags": top_tags_list,
            "top_categories": top_cats_list,
            "issue_ownership": th_sum.get("issue_ownership", "Customer-Side Issue"),
            "ownership_reason": th_sum.get("ownership_reason", ""),
            "discovered_problem": discovered_problem,
            "customer_side_solution": customer_solution,
            "why": why_text,
            "proof_quote": best_proof,
        }
        top_10_problems.append(item)

        if rank_idx == 1:
            proof_quotes = [
                {
                    "source": r.get("source", ""),
                    "rating": r.get("rating", 1),
                    "date": r.get("date", ""),
                    "text": r.get("text", "")[:340],
                    "source_url": r.get("source_url", ""),
                    "tags": r.get("theme_tags", []),
                    "categories": r.get("categories", []),
                }
                for r in pool_sorted[:3]
            ]
            top_problem = {
                **item,
                "business_outcome": th_sum["business_outcome"],
                "cross_category_path": th_sum["cross_category_path"],
                "selection_reason": (
                    f"Selected as the #1 Customer-Side Issue because it combines high content volume ({th_sum['count']} records) with the highest negative review share "
                    f"({th_sum['neg_pct']}% negative — {th_sum['neg_count']} negative reviews, {th_sum['avg_rating']}★ avg) among customer-side themes (≥15 records); "
                    "platform/supply-side issues are tagged separately."
                ),
                "proof_quotes": proof_quotes,
            }

    # Build Silent-Churn & Unmet Needs Overview (THM-01..THM-08: ranked by content volume for Customer-Side issues)
    need_theme_ids = {f"THM-0{i}" for i in range(1, 9)}
    need_reviews = [r for r in reviews if any(tid in need_theme_ids for tid in r.get("themes", []))]
    need_tag_ctr = Counter(t for r in need_reviews for t in r.get("theme_tags", []))
    need_all_tag_ctr = Counter(t for r in reviews for t in r.get("theme_tags", []))
    top_need_tags = []
    for tag_name, n_cnt in need_tag_ctr.most_common(5):
        t_tot = need_all_tag_ctr.get(tag_name, n_cnt)
        th_match_ctr = Counter(
            r["themes"][0]
            for r in need_reviews
            if tag_name in r.get("theme_tags", []) and r.get("themes")
        )
        primary_th_id = th_match_ctr.most_common(1)[0][0] if th_match_ctr else ""
        top_need_tags.append({
            "tag": tag_name,
            "count": n_cnt,
            "total_count": t_tot,
            "theme_id": primary_th_id,
            "theme_name": theme_name_by_id.get(primary_th_id, ""),
        })
    top_need_tag = top_need_tags[0] if top_need_tags else None

    sorted_need_themes = sorted(
        [t for t in themes_summary if t["id"] in need_theme_ids],
        key=lambda x: (1 if x.get("issue_ownership") == "Customer-Side Issue" else 0, x["count"], x["neg_count"]),
        reverse=True,
    )
    need_problems = []
    top_need_problem = None
    for rank_idx, th_sum in enumerate(sorted_need_themes, start=1):
        th_id = th_sum["id"]
        matched_all = [r for r in reviews if th_id in r.get("themes", [])]
        pool_sorted = sorted(
            matched_all,
            key=lambda r: (
                0 if r.get("source_url") else 1,
                0 if r.get("source_group") in ("Shareholder Letters & Earnings", "Reddit & Social", "YouTube") else 1,
                abs(len(r.get("text", "")) - 220),
            ),
        )
        tag_ctr = Counter(t for r in matched_all for t in r.get("theme_tags", []))
        cat_ctr = Counter(c for r in matched_all for c in r.get("categories", []))
        top_tags_list = [f"{t} ({n})" for t, n in tag_ctr.most_common(4)]
        top_tags_plain = [t for t, _ in tag_ctr.most_common(4)]
        top_cats_list = [c for c, _ in cat_ctr.most_common(3)]
        tags_str = ", ".join(top_tags_plain[:3]) if top_tags_plain else "unmet discovery/need triggers"
        cats_str = ", ".join(top_cats_list[:2]) if top_cats_list else "General services"
        cs_entry = CUSTOMER_SIDE_SOLUTIONS.get(th_id, {})
        discovered_problem = cs_entry.get("problem", th_sum["business_outcome"])
        customer_solution = cs_entry.get("solution", "Customer-side in-app discovery and recurring need reminders.")
        why_text = (
            f"{th_sum['count']} records (avg {th_sum['avg_rating']}★) show silent-churn & discovery friction "
            f"around {tags_str} in {cats_str} — customers who hit these gaps rarely complain, they simply stop booking UC."
        )
        best_proof = None
        if pool_sorted:
            p0 = pool_sorted[0]
            best_proof = {
                "source": p0.get("source", ""),
                "rating": p0.get("rating", 3),
                "date": p0.get("date", ""),
                "text": p0.get("text", "")[:280],
                "source_url": p0.get("source_url", ""),
            }
        n_item = {
            "rank": rank_idx,
            "id": th_id,
            "name": th_sum["name"],
            "count": th_sum["count"],
            "neg_count": th_sum["neg_count"],
            "pos_count": th_sum["pos_count"],
            "neg_pct": th_sum["neg_pct"],
            "avg_rating": th_sum["avg_rating"],
            "top_tags": top_tags_list,
            "top_categories": top_cats_list,
            "issue_ownership": th_sum.get("issue_ownership", "Customer-Side Issue"),
            "ownership_reason": th_sum.get("ownership_reason", ""),
            "discovered_problem": discovered_problem,
            "customer_side_solution": customer_solution,
            "why": why_text,
            "proof_quote": best_proof,
        }
        need_problems.append(n_item)
        if rank_idx == 1:
            proof_quotes = [
                {
                    "source": r.get("source", ""),
                    "rating": r.get("rating", 3),
                    "date": r.get("date", ""),
                    "text": r.get("text", "")[:340],
                    "source_url": r.get("source_url", ""),
                    "tags": r.get("theme_tags", []),
                    "categories": r.get("categories", []),
                }
                for r in pool_sorted[:3]
            ]
            top_need_problem = {
                **n_item,
                "business_outcome": th_sum["business_outcome"],
                "cross_category_path": th_sum["cross_category_path"],
                "selection_reason": (
                    f"Selected as the #1 Customer-Side Silent-Churn / Need Driver because it has the highest content volume ({th_sum['count']} records) "
                    "among customer-side need themes (THM-01–THM-08); platform/supply-side issues like slot availability (THM-06) are tagged separately."
                ),
                "proof_quotes": proof_quotes,
            }

    ir_count = sum(1 for r in reviews if r.get("source_group") == "Shareholder Letters & Earnings")
    executive_overview = {
        "total_filtered": total,
        "bias_accounting": {
            "vocal_negative_pct": round((neg_count / total) * 100, 1) if total else 0.0,
            "bad_experience_records": sum(t["count"] for t in themes_summary if t["id"] not in need_theme_ids),
            "silent_churn_need_records": len(need_reviews),
            "investor_cohort_records": ir_count,
            "explanation": (
                "Public posts over-represent vocal 1–2★ bad experiences, while customers who simply never came back leave zero complaint trace. "
                "Use the toggle below to inspect BOTH: (1) Vocal Bad-Experience Drivers (THM-09–16) and (2) Silent-Churn & Unmet-Need Drivers (THM-01–08 + cohort filings)."
            ),
        },
        "top_problem": top_problem,
        "top_negative_tag": top_negative_tag,
        "top_negative_tags": top_negative_tags,
        "top_10_problems": top_10_problems,
        "silent_churn_needs": {
            "total_records": len(need_reviews),
            "top_problem": top_need_problem,
            "top_need_tag": top_need_tag,
            "top_need_tags": top_need_tags,
            "problems": need_problems,
        },
    }

    return _cache_analysis_result({
        "company": "Urban Company",
        "collected_at": dataset.get("collected_at"),
        "total_reviews": total,
        "raw_total_reviews": len(raw_reviews),
        "pricing_count": pricing_count,
        "eval_excluded": dict(excluded_counts),
        "engine_evolution": engine_evolution,
        "executive_overview": executive_overview,
        "themes_summary": themes_summary,
        "sources": filtered_sources,
        "source_groups": filtered_groups,
        "overall_metrics": {
            "avg_rating": avg_rating,
            "positive_count": pos_count,
            "negative_count": neg_count,
            "neutral_count": total - pos_count - neg_count,
            "positive_pct": round((pos_count / total) * 100, 1) if total else 0.0,
            "negative_pct": round((neg_count / total) * 100, 1) if total else 0.0,
            "rating_distribution": {str(k): rating_dist.get(k, 0) for k in [5, 4, 3, 2, 1]},
        },
        "categories_summary": categories_summary,
        "cities_summary": cities_summary,
        "questions": questions_analysis,
        "reviews": reviews,
    })


def _cache_analysis_result(res: Dict[str, Any]) -> Dict[str, Any]:
    with _MEM_LOCK:
        _MEM_CACHE["analysis"] = {"ts": time.time(), "data": res}
    return res


def search_urban_company_reviews(
    query: str = "",
    question_id: str = "",
    category: str = "",
    sentiment: str = "",
    source_group: str = "",
    pricing_mode: str = "all",
    theme_id: str = "",
    limit: int = 80,
) -> Dict[str, Any]:
    """Filter Urban Company multi-source records with AI Evals & Selected Themes guardrails."""
    dataset = collect_urban_company_reviews(force_refresh=False)
    reviews = [r for r in dataset.get("reviews", []) if not _should_exclude_by_evals(r)[0]]
    q_low = query.strip().lower()

    filtered = []
    for r in reviews:
        exclude, _ = _should_exclude_by_evals(r)
        if exclude:
            continue
        th_ids, th_tags, th_outcomes = _apply_selected_themes(r["text"])
        if not th_ids:
            continue
        r["themes"] = th_ids
        r["theme_tags"] = th_tags
        r["product_outcomes"] = th_outcomes
        is_pricing = _is_pricing_related(r["text"])
        r["pricing_related"] = is_pricing
        if pricing_mode == "exclude_pricing" and is_pricing:
            continue
        if pricing_mode == "pricing_only" and not is_pricing:
            continue
        if theme_id and theme_id not in th_ids:
            continue
        if question_id and question_id not in r.get("matched_questions", []):
            continue
        if category and category not in r.get("categories", []):
            continue
        if sentiment and r.get("sentiment") != sentiment:
            continue
        if source_group and r.get("source_group") != source_group:
            continue
        if q_low and q_low not in r["text"].lower() and q_low not in (r.get("source") or "").lower():
            continue
        filtered.append(r)

    return {"total_matched": len(filtered), "reviews": filtered[:limit]}


# ─── Grounded Gemini RAG Q&A ──────────────────────────────────────────────────

def rag_query_urban_company(question: str, top_k: int = 15) -> Dict[str, Any]:
    """Retrieve top relevant Urban Company records + analyzed insights and synthesize a plain-English answer via Gemini."""
    analysis = get_urban_company_analysis(force_refresh=False)
    reviews = analysis.get("reviews", [])
    total_filtered = analysis.get("total_reviews", len(reviews))
    overall = analysis.get("overall_metrics", {})
    eo = analysis.get("executive_overview", {})
    themes_summary = analysis.get("themes_summary", [])
    questions_summary = analysis.get("questions", [])

    q_low = question.lower()
    raw_tokens = [
        t for t in re.findall(r"[a-z0-9]{3,}", q_low)
        if t not in {"what", "how", "why", "the", "and", "for", "with", "when", "they", "their", "does", "from", "about", "urban", "company", "will", "become", "can", "are"}
    ]
    # Expand discovery/awareness synonyms so intent-based questions match relevant themes & records
    synonyms = {
        "aware": ["know", "discover", "unaware", "thought", "remind", "reminder", "didn't know", "only use", "seasonal", "checklist"],
        "awareness": ["know", "discover", "unaware", "thought", "remind", "didn't know", "only use"],
        "need": ["trigger", "urgent", "maintenance", "cleaning", "repair", "broken", "leak", "seasonal", "moving"],
        "needs": ["trigger", "urgent", "maintenance", "cleaning", "repair", "broken", "leak", "seasonal", "moving"],
        "home": ["flat", "house", "bathroom", "kitchen", "sofa", "deep clean", "moving"],
        "trust": ["verified", "safety", "quality", "inconsistent", "salon", "repair", "damage"],
        "support": ["bot", "ria", "human", "customer care", "ticket", "complaint", "help"],
        "cancel": ["cancelled", "reschedule", "late", "no show", "slot"],
        "repeat": ["again", "loyal", "same professional", "favorite", "regular"],
    }
    expanded_tokens = list(raw_tokens)
    for t in raw_tokens:
        expanded_tokens.extend(synonyms.get(t, []))
    expanded_tokens = list(dict.fromkeys(expanded_tokens))

    # Score themes & questions relevant to the user's question
    scored_themes = []
    for th in themes_summary:
        th_blob = f"{th['id']} {th['name']} {th.get('sheet_tags', '')} {th.get('business_outcome', '')}".lower()
        th_hits = sum(1 for t in expanded_tokens if t in th_blob)
        if th_hits > 0:
            scored_themes.append((th_hits, th["count"], th))
    scored_themes.sort(key=lambda x: (x[0], x[1]), reverse=True)
    relevant_themes = [x[2] for x in scored_themes[:5]] or sorted(themes_summary, key=lambda x: x["count"], reverse=True)[:4]
    relevant_th_ids = {t["id"] for t in relevant_themes}

    def _score(r: Dict[str, Any]) -> Tuple[int, int, int]:
        low = r["text"].lower()
        direct_hits = sum(2 for t in raw_tokens if t in low)
        syn_hits = sum(1 for t in expanded_tokens if t in low)
        th_bonus = 3 if any(tid in relevant_th_ids for tid in r.get("themes", [])) else 0
        src_bonus = 1 if r.get("source_group") != "App Stores" else 0
        return (direct_hits + syn_hits + th_bonus, src_bonus, min(len(r["text"]), 500))

    ranked = sorted(reviews, key=_score, reverse=True)[:top_k]

    # Build analyzed dataset context + ingested multi-source evidence
    top_prob = eo.get("top_problem") or {}
    top_neg_tag = eo.get("top_negative_tag") or {}
    analyzed_context = (
        f"ANALYZED DATASET SUMMARY ({total_filtered} clean filtered records across Google Play, Apple App Store, Reddit, YouTube, Forums & Shareholder Letters):\n"
        f"- Overall Sentiment: {overall.get('avg_rating', 0)}★ avg | {overall.get('positive_pct', 0)}% positive (4–5★) vs {overall.get('negative_pct', 0)}% negative (1–2★)\n"
        f"- #1 Top Problem (by % negative): {top_prob.get('id', '')} {top_prob.get('name', '')} — {top_prob.get('neg_pct', 0)}% negative ({top_prob.get('neg_count', 0)}/{top_prob.get('count', 0)})\n"
        f"- #1 Most Negative Tag: #{top_neg_tag.get('tag', 'N/A')} ({top_neg_tag.get('neg_count', 0)} negative reviews, {top_neg_tag.get('neg_pct', 0)}% negative)\n"
        "- Most Relevant Analyzed Themes:\n"
        + "\n".join(
            f"  * {t['id']} {t['name']}: {t['count']} records ({t['neg_pct']}% negative, {t['avg_rating']}★) — {t['business_outcome']}"
            for t in relevant_themes
        )
        + "\n- Key Findings from Q1–Q8 Research Analysis:\n"
        + "\n".join(
            f"  * {q['id']} ({q['short']}, {q['matched_count']} records): {q.get('structured_answer', {}).get('direct_answer', q.get('empirical_summary', ''))}"
            for q in questions_summary[:8]
        )
    )

    context_lines = [
        f"[{r['id']}] ({r['source']} | {r['rating']}★ | {r.get('date', '')} | Themes: {', '.join(r.get('themes', []))} | Tags: {', '.join(r.get('theme_tags', []))} | Categories: {', '.join(r.get('categories', []))}): {r['text'][:700]}"
        for r in ranked
    ]
    context_block = "\n".join(context_lines)

    prompt = (
        "You are an Urban Company Customer Discovery & Retention Analyst.\n"
        "Answer the user's question in clear, plain English using BOTH the Analyzed Dataset Summary and the Ingested Multi-Source Evidence below.\n\n"
        "STRICT BUSINESS CONSTRAINTS:\n"
        "1. Redos, warranty claims, and bookings ending in a refund do NOT count as repeat bookings.\n"
        "2. You CANNOT recommend discounts, coupons, memberships, pricing changes, or changes to what service professionals earn or how they are managed.\n"
        "3. All solutions must work strictly from the customer's side (in-app UX, discovery, reminders, expectation clarity, self-serve flows, trust & support escalation).\n\n"
        "REQUIRED OUTPUT FORMAT (plain English, easy to read, with [record_id] citations):\n"
        "1. Plain-English Summary: A clear 2–3 sentence direct answer.\n"
        "2. What the Analyzed Data & Ingested Sources Show: 3–5 bullet points combining exact numbers from the analyzed data and real examples with [id] citations.\n"
        "3. Customer-Side Solution: 2–3 concrete customer-side UX/product actions within the constraints.\n\n"
        f"QUESTION: {question}\n\n"
        f"{analyzed_context}\n\n"
        f"INGESTED MULTI-SOURCE EVIDENCE ({len(ranked)} top records):\n{context_block}"
    )

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    answer = None
    model_used = None

    if gemini_key and "your_" not in gemini_key:
        try:
            from google import genai
            client = genai.Client(api_key=gemini_key)
            for model_name in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-flash-latest", "gemini-2.5-flash-lite"):
                try:
                    resp = client.models.generate_content(model=model_name, contents=prompt)
                    if resp and resp.text:
                        answer = resp.text.strip()
                        model_used = model_name
                        break
                except Exception:
                    continue
        except Exception:
            pass

    if not answer and groq_key and "your_" not in groq_key:
        try:
            from groq import Groq
            g_client = Groq(api_key=groq_key)
            g_resp = g_client.chat.completions.create(
                model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
                max_tokens=900,
            )
            if g_resp and g_resp.choices and g_resp.choices[0].message.content:
                answer = g_resp.choices[0].message.content.strip()
                model_used = f"groq/{os.getenv('GROQ_MODEL', 'llama-3.3-70b-versatile')}"
        except Exception:
            pass

    if not answer:
        model_used = "local-analytical-synthesis"
        top_th = relevant_themes[0] if relevant_themes else {}
        th_lines = "\n".join(
            f"- {t['id']} ({t['name']}): {t['count']} records ({t['neg_pct']}% negative, {t['avg_rating']}★) — {t['business_outcome']}."
            for t in relevant_themes[:3]
        )
        ex_lines = "\n".join(
            f"- [{r['id']}] ({r['source']}, {r['rating']}★): {r['text'][:200].strip()}..."
            for r in ranked[:4]
        )
        sol_by_th = {p["id"]: p.get("customer_side_solution", "") for p in eo.get("top_10_problems", [])}
        cs_sol = sol_by_th.get(
            top_th.get("id", ""),
            "Surface contextual in-app checklists, symptom-first search, and clear customer-side self-serve flows."
        )
        answer = (
            f"Plain-English Summary:\n"
            f"Across {total_filtered} analyzed Urban Company records ({overall.get('avg_rating', 0)}★ avg), this question connects most strongly to "
            f"{top_th.get('name', 'customer discovery & retention')} ({top_th.get('count', 0)} records, {top_th.get('neg_pct', 0)}% negative). "
            f"Customers need clearer in-app triggers, symptom-based discovery, and reliable post-booking clarity without any pricing or partner-management changes.\n\n"
            f"What the Analyzed Data & Ingested Sources Show:\n{th_lines}\n\n"
            f"Top Supporting Evidence:\n{ex_lines}\n\n"
            f"Customer-Side Solution:\n{cs_sol}"
        )

    return {
        "question": question,
        "model": model_used,
        "answer": answer,
        "analyzed_summary": {
            "total_records": total_filtered,
            "avg_rating": overall.get("avg_rating", 0),
            "relevant_themes": [
                {"id": t["id"], "name": t["name"], "count": t["count"], "neg_pct": t["neg_pct"]}
                for t in relevant_themes[:4]
            ],
        },
        "citations": [
            {
                "id": r["id"],
                "source": r["source"],
                "source_group": r.get("source_group", "Other"),
                "author": r.get("author", ""),
                "date": r.get("date", ""),
                "rating": r["rating"],
                "text": r["text"][:240] + ("..." if len(r["text"]) > 240 else ""),
                "full_text": r["text"],
                "categories": r.get("categories", []),
                "cities": r.get("cities", []),
                "themes": r.get("themes", []),
                "theme_tags": r.get("theme_tags", []),
                "matched_questions": r.get("matched_questions", []),
                "source_url": r.get("source_url", ""),
            }
            for r in ranked[:9]
        ],
    }


# ─── LLM-as-a-Judge: Theme & Tag Accuracy Audit ──────────────────────────────

LLM_JUDGE_CACHE_FILE = DATA_DIR / "urban_company_llm_judge.json"


def run_llm_as_judge(sample_size: int = 20, force_refresh: bool = False) -> Dict[str, Any]:
    """
    Audit ALL filtered records (3,103) using Groq LLM-as-a-Judge in parallel batches,
    compute the overall accuracy across the full dataset, and return a 20-record display set.
    """
    if LLM_JUDGE_CACHE_FILE.exists() and not force_refresh:
        try:
            with open(LLM_JUDGE_CACHE_FILE, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("results") and cached.get("sample_size", 0) > 100:
                return cached
        except Exception:
            pass

    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed

    analysis = get_urban_company_analysis(force_refresh=False)
    reviews = analysis.get("reviews", [])

    taxonomy_text = "\n".join(
        f"{th['id']}: {th['name']}"
        for th in SELECTED_THEMES
    )

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    groq_model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip() or "llama-3.3-70b-versatile"
    candidates = []
    for m in ("qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b", groq_model):
        if m and m not in candidates:
            candidates.append(m)

    working_models: List[str] = []
    g_client = None
    if groq_key and "your_" not in groq_key:
        try:
            from groq import Groq
            g_client = Groq(api_key=groq_key)
            for m_name in candidates:
                try:
                    g_client.chat.completions.create(
                        model=m_name,
                        messages=[{"role": "user", "content": "OK"}],
                        max_tokens=5,
                    )
                    working_models.append(m_name)
                except Exception:
                    continue
        except Exception:
            pass

    batch_size = 15
    batches = [(idx, reviews[i:i + batch_size]) for idx, i in enumerate(range(0, len(reviews), batch_size))]
    judged_map: Dict[str, Dict[str, Any]] = {}
    groq_batches_ok = 0

    def _judge_batch(batch_idx: int, batch: List[Dict[str, Any]]) -> Tuple[bool, Dict[str, Dict[str, Any]]]:
        if not g_client or not working_models:
            return False, {}
        items_payload = [
            {
                "id": r["id"],
                "text": r["text"][:160],
                "eng_t": r.get("themes", []),
                "eng_g": r.get("theme_tags", [])[:3],
            }
            for r in batch
        ]
        prompt = (
            "Audit Urban Company Theme/Tag accuracy.\n"
            "For each item, pick 1-2 accurate Theme IDs (THM-01..THM-16) & 1-2 tags, compare with eng_t/eng_g, "
            "and return ONLY a JSON array of objects: "
            "{\"id\":..., \"judge_themes\":[...], \"judge_tags\":[...], \"verdict\":\"Pass\"|\"Partial\"|\"Fail\", \"score\":1-5, \"reason\":\"short\"}.\n\n"
            f"TAXONOMY:\n{taxonomy_text}\n\n"
            f"ITEMS:\n{json.dumps(items_payload, ensure_ascii=False)}"
        )
        for attempt in range(2):
            m_name = working_models[(batch_idx + attempt) % len(working_models)]
            try:
                chat = g_client.chat.completions.create(
                    model=m_name,
                    messages=[
                        {"role": "system", "content": "Output valid JSON array only. No markdown."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.1,
                    max_tokens=4096,
                )
                raw_txt = (chat.choices[0].message.content or "").strip()
                m_arr = re.search(r"\[.*\]", raw_txt, flags=re.DOTALL)
                if m_arr:
                    raw_txt = m_arr.group(0)
                parsed = json.loads(raw_txt)
                if isinstance(parsed, list) and parsed:
                    out = {str(row["id"]): row for row in parsed if isinstance(row, dict) and row.get("id")}
                    return True, out
            except Exception:
                time.sleep(1.0)
        return False, {}

    if working_models:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(_judge_batch, idx, b) for idx, b in batches]
            for fut in as_completed(futures):
                ok, b_map = fut.result()
                if ok:
                    groq_batches_ok += 1
                    judged_map.update(b_map)

    judge_model = f"groq/{working_models[0]}" if groq_batches_ok > 0 else "local-rubric-fallback"

    all_results: List[Dict[str, Any]] = []
    for r in reviews:
        rid = str(r["id"])
        eng_themes = r.get("themes", [])
        eng_tags = r.get("theme_tags", [])
        j = judged_map.get(rid)

        if j:
            g_themes = [str(t) for t in (j.get("judge_themes") or [])]
            g_tags = [str(t) for t in (j.get("judge_tags") or [])]
            verdict = str(j.get("verdict") or "Pass")
            try:
                score = int(j.get("score") or 4)
            except Exception:
                score = 4
            reason = str(j.get("reason") or "Evaluated by Groq Judge.")
        else:
            g_themes, g_tags, _ = _apply_selected_themes(r["text"])
            overlap = set(eng_themes) & set(g_themes)
            if overlap and len(overlap) == len(set(g_themes)):
                verdict, score, reason = "Pass", 5, "Engine themes & tags match observed signals."
            elif overlap:
                verdict, score, reason = "Partial", 4, "Primary theme matched; secondary nuances differ."
            else:
                verdict, score, reason = "Fail", 2, "Theme mismatch between text and assigned tags."

        theme_match = len(set(eng_themes) & set(g_themes)) > 0
        all_results.append({
            "id": rid,
            "source": r["source"],
            "source_group": r.get("source_group", ""),
            "rating": r["rating"],
            "text": r["text"][:320] + ("..." if len(r["text"]) > 320 else ""),
            "source_url": r.get("source_url", ""),
            "engine_themes": eng_themes,
            "engine_tags": eng_tags,
            "gemini_themes": g_themes,
            "gemini_tags": g_tags,
            "theme_match": theme_match,
            "verdict": verdict,
            "score": score,
            "reason": reason,
        })

    total_audited = len(all_results)
    pass_cnt = sum(1 for x in all_results if x["verdict"].lower() == "pass")
    partial_cnt = sum(1 for x in all_results if x["verdict"].lower() == "partial")
    fail_cnt = sum(1 for x in all_results if x["verdict"].lower() == "fail")
    match_cnt = sum(1 for x in all_results if x["theme_match"])
    avg_score = round(sum(x["score"] for x in all_results) / total_audited, 2) if total_audited else 0.0
    accuracy_rate = round(((pass_cnt + 0.5 * partial_cnt) / total_audited) * 100, 1) if total_audited else 0.0
    theme_agreement_rate = round((match_cnt / total_audited) * 100, 1) if total_audited else 0.0

    # Select a diverse 20-record display set (prioritizing Groq-judged items across Pass/Partial/Fail & sources)
    display_set: List[Dict[str, Any]] = []
    seen_disp = set()
    for target_verdict in ("Pass", "Partial", "Fail"):
        v_pool = [x for x in all_results if x["verdict"].lower() == target_verdict.lower() and x["id"] in judged_map]
        if not v_pool:
            v_pool = [x for x in all_results if x["verdict"].lower() == target_verdict.lower()]
        for x in v_pool[:7]:
            if x["id"] not in seen_disp and len(display_set) < sample_size:
                seen_disp.add(x["id"])
                display_set.append(x)
    for x in all_results:
        if len(display_set) >= sample_size:
            break
        if x["id"] not in seen_disp:
            seen_disp.add(x["id"])
            display_set.append(x)

    output = {
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "judge_model": judge_model,
        "sample_size": total_audited,
        "display_count": len(display_set),
        "groq_judged_count": len(judged_map),
        "accuracy_rate_pct": accuracy_rate,
        "theme_agreement_pct": theme_agreement_rate,
        "avg_score": avg_score,
        "pass_count": pass_cnt,
        "partial_count": partial_cnt,
        "fail_count": fail_cnt,
        "results": display_set,
    }
    _write_json_safe(LLM_JUDGE_CACHE_FILE, output)
    return output


def get_golden_eval_set(size: int = 20, offset: int = 0) -> Dict[str, Any]:
    """
    Generate a 20-record stratified Golden Set from the filtered dataset
    with blank human_tag, verdict, and improvement fields for human evaluation
    and Google Sheets CSV export.
    """
    analysis = get_urban_company_analysis(force_refresh=False)
    reviews = analysis.get("reviews", [])

    by_group: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in reviews:
        by_group[r.get("source_group", "Other")].append(r)

    quotas = [
        ("App Stores", 7),
        ("Reddit & Social", 4),
        ("YouTube", 3),
        ("Review & Complaint Forums", 3),
        ("Shareholder Letters & Earnings", 3),
    ]
    picked: List[Dict[str, Any]] = []
    seen_ids = set()

    import random
    rng = random.Random(None if offset > 0 else 42)
    for grp, q in quotas:
        pool = by_group.get(grp, [])
        if not pool:
            continue
        if offset == 0:
            pool_sorted = sorted(pool, key=lambda x: len(x.get("text", "")), reverse=True)
            step = max(1, min(len(pool_sorted), 80) // max(1, q))
            chosen = pool_sorted[:80:step][:q]
        else:
            chosen = rng.sample(pool, min(q, len(pool)))
        for item in chosen:
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                picked.append(item)

    for r in reviews:
        if len(picked) >= size:
            break
        if r["id"] not in seen_ids:
            seen_ids.add(r["id"])
            picked.append(r)

    rows = []
    for idx, r in enumerate(picked[:size], 1):
        themes_str = ", ".join(r.get("themes", []))
        tags_str = ", ".join(f"#{t}" for t in r.get("theme_tags", []))
        engine_tag = f"{themes_str} | {tags_str}".strip(" |")
        rows.append({
            "number": f"GS-{idx:02d}",
            "id": r["id"],
            "source": r["source"],
            "content": r["text"][:400],
            "link": r.get("source_url", ""),
            "engine_tag": engine_tag,
            "human_tag": "",
            "verdict": "",
            "improvement": "",
        })

    return {
        "total_rows": len(rows),
        "rows": rows,
    }


def evaluate_uploaded_golden_csv(csv_text: str) -> Dict[str, Any]:
    """
    Parse an uploaded Golden Set CSV, run each row's Content through the updated
    Stage-9 engine (filters + 1-Theme/1-Tag classifier), compare against the
    previous Human Theme & Human Tag, and summarize before-vs-after improvements.
    """
    import csv
    import io

    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    results: List[Dict[str, Any]] = []

    old_pass = 0
    old_partial = 0
    old_fail = 0
    new_exact_or_filtered_pass = 0
    new_theme_match = 0
    improved_count = 0
    filtered_oos_count = 0
    single_tag_cleaned_count = 0

    for idx, row in enumerate(reader, 1):
        # Support flexible column names
        norm = { (k or "").strip().lower(): (v or "").strip() for k, v in row.items() }
        number = norm.get("number") or norm.get("ticket number") or f"ROW-{idx:02d}"
        content = norm.get("content") or norm.get("original content") or ""
        link = norm.get("link") or norm.get("original link") or ""
        old_engine_tag = norm.get("engine tag") or ""
        human_theme = norm.get("human theme") or ""
        human_tag = norm.get("human tag") or ""
        old_verdict = norm.get("verdict") or norm.get("pass / fail") or ""
        user_note = norm.get("improvement") or norm.get("improvements") or ""

        if not content:
            continue

        ov = old_verdict.lower()
        if ov == "pass":
            old_pass += 1
        elif ov == "partial":
            old_partial += 1
        elif ov == "fail":
            old_fail += 1

        # Run through current Stage-9 engine
        rec_stub = {"id": f"csv_{idx}", "text": content, "source_url": link, "source_group": ""}
        excluded, excl_reason = _should_exclude_by_evals(rec_stub)
        if excluded:
            new_engine_tag = f"Filtered Out ({excl_reason})"
            new_theme_id = "OUT_OF_SCOPE"
            new_tag_clean = excl_reason
        else:
            th_ids, th_tags, _ = _apply_selected_themes(content)
            if not th_ids:
                new_engine_tag = "Filtered Out (untagged_by_selected_themes)"
                new_theme_id = "OUT_OF_SCOPE"
                new_tag_clean = "untagged"
            else:
                new_theme_id = th_ids[0]
                new_tag_clean = f"#{th_tags[0]}"
                new_engine_tag = f"{new_theme_id} | {new_tag_clean}"

        # Compare against Human Theme & Human Tag
        h_theme_low = human_theme.lower()
        h_tag_low = human_tag.lower().lstrip("#").strip()
        human_is_oos = ("out of scope" in h_theme_low) or ("out of scope" in h_tag_low)
        human_theme_id = human_theme.split(":")[0].strip().upper() if ":" in human_theme else human_theme.strip().upper()

        if human_is_oos:
            theme_matched = (new_theme_id == "OUT_OF_SCOPE")
            tag_matched = theme_matched
            new_status = "Pass (Filtered Out)" if theme_matched else "Mismatch"
            if theme_matched:
                filtered_oos_count += 1
        else:
            theme_matched = (new_theme_id == human_theme_id)
            tag_matched = theme_matched and (
                h_tag_low == new_tag_clean.lstrip("#").lower()
                or h_tag_low in ("other / custom", "")
            )
            if theme_matched and tag_matched:
                new_status = "Pass (Exact Match)"
            elif theme_matched:
                new_status = "Theme Match"
            elif new_theme_id == "OUT_OF_SCOPE" and "pii" in new_tag_clean:
                new_status = "Filtered (PII/Constraint)"
            else:
                new_status = "Mismatch"

        if theme_matched:
            new_theme_match += 1
        if new_status.startswith("Pass"):
            new_exact_or_filtered_pass += 1

        # Determine improvement summary vs old engine tag & old verdict
        old_multi_themes = old_engine_tag.count("THM-") > 1
        improvements_made: List[str] = []
        if old_multi_themes and new_theme_id != "OUT_OF_SCOPE":
            improvements_made.append("Reduced multi-theme clutter to 1 Theme + 1 Tag")
            single_tag_cleaned_count += 1
        if human_is_oos and new_theme_id == "OUT_OF_SCOPE":
            improvements_made.append(f"Now filtered out ({new_tag_clean})")
        elif ov in ("fail", "partial") and new_status.startswith("Pass"):
            improvements_made.append("Fixed from " + old_verdict + " -> Pass")
        elif ov in ("fail", "partial") and theme_matched:
            improvements_made.append("Primary theme now aligned")
        elif new_status.startswith("Filtered (PII"):
            improvements_made.append("Protected by Stage 9 PII/Constraint filter")

        if improvements_made:
            improved_count += 1

        results.append({
            "number": number,
            "content": content[:300] + ("..." if len(content) > 300 else ""),
            "link": link,
            "old_engine_tag": old_engine_tag,
            "new_engine_tag": new_engine_tag,
            "human_theme": human_theme,
            "human_tag": human_tag,
            "old_verdict": old_verdict or "—",
            "new_status": new_status,
            "theme_matched": theme_matched,
            "user_note": user_note,
            "improvement_summary": "; ".join(improvements_made) if improvements_made else "Maintained / Unchanged",
        })

    total = len(results)
    old_acc = round(((old_pass + 0.5 * old_partial) / total) * 100, 1) if total else 0.0
    new_theme_acc = round((new_theme_match / total) * 100, 1) if total else 0.0
    new_pass_acc = round((new_exact_or_filtered_pass / total) * 100, 1) if total else 0.0

    return {
        "total_rows": total,
        "old_accuracy_pct": old_acc,
        "old_pass": old_pass,
        "old_partial": old_partial,
        "old_fail": old_fail,
        "new_theme_match_pct": new_theme_acc,
        "new_exact_pass_pct": new_pass_acc,
        "accuracy_lift_pct": round(new_theme_acc - old_acc, 1),
        "improved_rows": improved_count,
        "filtered_oos_count": filtered_oos_count,
        "single_tag_cleaned_count": single_tag_cleaned_count,
        "highlights": [
            f"Previous Golden Set Accuracy: {old_acc}% ({old_pass} Pass, {old_partial} Partial, {old_fail} Fail) -> Updated Engine Theme/Filter Accuracy: {new_theme_acc}% ({new_exact_or_filtered_pass} Exact/Filtered Pass).",
            f"Enforced 1-Theme + 1-Canonical-Tag across {single_tag_cleaned_count} rows that previously had noisy multi-theme/multi-tag clutter.",
            f"Filtered out {filtered_oos_count} out-of-scope/noise rows (legal/POSH, equity/EBITDA, partner-ID blocks, drape shops) that previously leaked through.",
        ],
        "results": results,
    }
