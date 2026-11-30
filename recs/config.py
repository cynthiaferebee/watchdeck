"""Configuration and 22-dimension System One rubric for WatchDeck recommendation pipeline."""

from __future__ import annotations

from pathlib import Path

VAULT_MOVIES_DIR = Path("/Users/mommy/Documents/HELIUM/Movies & TV")
PLUGIN_DIR = Path("/Users/mommy/Documents/HELIUM/.obsidian/plugins/watchdeck")
RECS_JSON_PATH = PLUGIN_DIR / "recommendations.json"
PLUGIN_DATA_PATH = PLUGIN_DIR / "data.json"

RECS_DIR = Path(__file__).resolve().parent
CACHE_DIR = RECS_DIR / ".cache"
IMDB_DIR = CACHE_DIR / "imdb"
DOSSIER_DIR = CACHE_DIR / "dossiers"
TMDB_DIR = CACHE_DIR / "tmdb"
CANDIDATE_CACHE_DIR = CACHE_DIR / "candidates"

# Titles explicitly ruled out by the user (never recommend)
RULED_OUT_TITLES = frozenset({
    "lioness",
    "special ops: lioness",
    "shogun",
    "shōgun",
    "the pitt",
})

# Narrow safe genre exclusions for Stage 1 TMDB discovery (no liked-genre whitelisting!)
# 27=Horror, 16=Animation, 10762=Kids, 10764=Reality, 10767=Talk, 10763=News,
# 10766=Soap, 10751=Family, 10402=Music, 10752=War (movie war combat; TV 10768 War & Politics stays!)
EXCLUDED_TMDB_GENRE_IDS = frozenset({27, 16, 10762, 10764, 10767, 10763, 10766, 10751, 10402, 10752})

# Era & war/WWII ranking balance (user feedback 2026-11-30):
# - 80% of recommendations from within the last 20 years, up to 20% high-bar "gems" from any earlier decade
# - Dampen straight WWII / battlefield war dramas unless clearly espionage/double-life tradecraft
RECENT_WINDOW_YEARS = 20
VINTAGE_MAX_SHARE = 0.20
VINTAGE_HURDLE_20_34 = -0.09
VINTAGE_HURDLE_35_PLUS = -0.14
VINTAGE_MIN_QUANTILE = 0.70
WAR_WWII_PENALTY = -0.25
WAR_WWII_SPY_EXEMPT_THRESHOLD = 0.45
WAR_WWII_PATTERN = (
    r"\b(world war|wwii|ww2|wwi|ww1|nazi|nazis|holocaust|auschwitz|ss officer|ss officers|"
    r"wehrmacht|u-boat|third reich|battlefield|soldiers|platoon|warfare|hitler|stalingrad|"
    r"normandy|d-day|allied forces|infantry|trench warfare|western front|eastern front|"
    r"luftwaffe|gestapo|concentration camp|war crimes|vietnam war|korean war|gulf war|"
    r"iraq war|afghanistan war|military combat|war film|war drama)\b"
)

# US TMDB watch provider IDs for Active & Burst discovery lanes
# Active: Netflix (8), Prime Video (9), Hulu (15), Max (1899), Peacock (386),
#         BritBox (151, 197, 1852), Paramount+ (531, 582, 2303, 2616, 1853)
US_ACTIVE_PROVIDER_IDS = "8|9|15|1899|386|151|197|1852|531|582|2303|2616|1853"
US_BURST_PROVIDER_IDS = "350|87"  # Apple TV+, Acorn TV

# Human-readable labels for Model D2 additive drivers (never expose snake_case in UI)
DRIVER_LABELS: dict[str, tuple[str, str]] = {
    "is_german": ("German-language series/film", "Non-German"),
    "is_subtitled_other": ("English/DE/FR audio", "Subtitled language"),
    "rubric_spy_geo_craft": ("Spy, geopolitics & tradecraft", "Light on spy/tradecraft"),
    "rubric_writing_pacing": ("Sharp writing & taut pacing", "Softer writing/pacing signal"),
    "rubric_rejector_mean": ("Clean tone (no rejectors)", "Tone/rejector risk"),
    "rt_critics": ("Strong RT Critics", "Lower RT Critics"),
    "rt_audience": ("Strong RT Audience", "Lower RT Audience"),
}

DECISION_ENDPOINT = "http://big-boy:8190/v1/decisions"
DECISION_MODEL = "LiquidAI/d1-2B-MLX-fp16"

WIKI_USER_AGENT = (
    "WatchDeckRecs/0.1 (personal non-commercial media analytics; "
    "https://github.com/cynthiaferebee/watchdeck)"
)

# Streaming subscriptions (US JustWatch / TMDB provider names, lowercased substrings)
ACTIVE_PROVIDERS = (
    "netflix",
    "amazon prime video",
    "prime video",
    "hulu",
    "max",
    "hbo max",
    "peacock",
    "britbox",
    "paramount",
)

BURST_PROVIDERS = (
    "apple tv",
    "starz",
    "showtime",
    "mgm+",
    "amc+",
    "acorn",
    "mubi",
    "criterion",
)

# 22-dimension System One rubric (verbatim dimension names from design spec)
RUBRIC_QUESTIONS: dict[str, str] = {
    # Story mechanics (7)
    "competence_tradecraft": (
        "Does this show or film foreground professional competence, specialized tradecraft, "
        "procedural skill, investigative rigor, or tactical problem-solving?"
    ),
    "double_life_deception": (
        "Does the story revolve around a double life, undercover identity, espionage, "
        "infiltration, or sustained high-stakes deception?"
    ),
    "geopolitical_historical_grounding": (
        "Is the story grounded in geopolitics, Cold War or intelligence history, statecraft, "
        "foreign policy, or real-world political/historical conflicts?"
    ),
    "institutional_power_dynamics": (
        "Does the plot focus on institutional power dynamics, bureaucratic maneuvering, "
        "backroom politics, legal/corporate/government hierarchy, or systemic intrigue?"
    ),
    "crime_heist_con": (
        "Does the premise center on organized crime, criminal enterprises, heists, "
        "cons, money laundering, or morally compromised underworld schemes?"
    ),
    "retro_period_texture": (
        "Does the show or film feature rich historical or retro period texture "
        "(e.g., 20th-century, Cold War, mid-century, or vintage era setting and detail)?"
    ),
    "grounded_speculative_premise": (
        "Does it feature a grounded, conceptually clever speculative, sci-fi, or high-concept "
        "premise played seriously for character or philosophical weight rather than pure spectacle?"
    ),
    # Tone & writing (from critic reception) (6)
    "contrarian_headstrong_lead": (
        "Does it feature a contrarian, headstrong, iconoclastic, fiercely independent, "
        "or rule-breaking protagonist who refuses to go along with the crowd?"
    ),
    "moral_ambiguity": (
        "Do the story and reception emphasize deep moral ambiguity, ethically compromised "
        "protagonists, antiheroes, or gray-area choices rather than clear-cut heroes vs. villains?"
    ),
    "dark_unpc_ironic_wit": (
        "Do critics or descriptions highlight sharp, dark, irreverent, cynical, satirical, "
        "dry, or un-PC ironic wit and dark comedy?"
    ),
    "dialogue_writing_praise": (
        "Do critics specifically praise the screenplay, razor-sharp dialogue, tight writing, "
        "character depth, or storytelling craft as standout strengths?"
    ),
    "taut_pacing_momentum": (
        "Do critics describe the pacing as taut, propulsive, suspenseful, addictive, "
        "or tightly plotted with strong episode-to-episode momentum?"
    ),
    "original_unpredictable_premise": (
        "Do critics praise the show or film as notably original, inventive, genre-bending, "
        "surprising, or unpredictable rather than formulaic?"
    ),
    # Observed rejector detectors (8)
    "populist_anticorporate_thesis": (
        "Is the central thesis built around populist anger, simplistic anti-corporate/anti-capitalist "
        "rebellion, or heavy-handed 'evil corporation vs. the little guy' messaging?"
    ),
    "secondhand_cringe_embarrassment": (
        "Does the humor or tension rely heavily on excruciating secondhand-embarrassment cringe, "
        "awkward social humiliation, or painful real-person pranks?"
    ),
    "cold_detached_aesthetic": (
        "Do critics describe the tone or pacing as chilly, icy, emotionally detached, "
        "self-consciously austere, overly slow, or prioritizing cold visual style over warmth/momentum?"
    ),
    "action_heavy_gunplay": (
        "Is it primarily an action-forward thriller driven by frequent gunplay, tactical shootouts, "
        "explosions, or combat set pieces rather than cerebral intrigue?"
    ),
    "gory_medical": (
        "Does it feature graphic, gory, or intense emergency-room medical trauma, surgeries, "
        "or visceral clinical procedures as a core element?"
    ),
    "coming_of_age": (
        "Is it primarily a coming-of-age story, teen drama, high-school/college youth story, "
        "or centered on adolescent growing pains?"
    ),
    "soapy_melodrama": (
        "Do critics or descriptions note soapy melodrama, contrived romantic triangles, "
        "or overwrought relationship soap-opera tropes?"
    ),
    "idealistic_earnest_preachy": (
        "Is the tone notably earnest, idealistic, sentimental, inspirational, feel-good, "
        "or morally preachy/didactic?"
    ),
    # Onboarding friction detector (separate head — NOT in taste penalty) (1)
    "slow_burn_ep1_3_onboarding": (
        "Do critics or reception notes indicate a slow-burn start, dense world-building, "
        "confusing or sluggish opening episodes (episodes 1-3), or that it requires patience before clicking?"
    ),
}

TASTE_RUBRIC_KEYS = [k for k in RUBRIC_QUESTIONS if k != "slow_burn_ep1_3_onboarding"]
ONBOARDING_RUBRIC_KEY = "slow_burn_ep1_3_onboarding"
