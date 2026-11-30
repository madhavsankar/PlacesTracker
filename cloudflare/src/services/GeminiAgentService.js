/**
 * GeminiAgentService — Natural Language Travel Logging & Trip Recommendation Engine.
 * Static prompt instructions, JSON schema, and model cascade are loaded from
 * `data/catalog/gemini_prompt_schema.json`.
 */

import {
  GEMINI_API_ENDPOINT,
  GEMINI_API_REVISION,
  GEMINI_MODEL_CASCADE,
} from "../config/constants.js";
import { ALIASES, GEMINI_CONFIG } from "../data/CatalogData.js";

export class GeminiAgentService {
  static DEFAULT_MODEL_CASCADE =
    Array.isArray(GEMINI_MODEL_CASCADE) && GEMINI_MODEL_CASCADE.length > 0
      ? GEMINI_MODEL_CASCADE
      : [
          "gemini-flash-latest",
          "gemini-3.8-flash",
          "gemini-3.6-flash",
          "gemini-3.5-flash-lite",
          "gemini-3.1-flash-lite",
          "gemini-flash-lite-latest",
        ];

  static _cachedCascade = null;
  static _cachedCascadeAt = 0;
  static _lastWorkingModel = null;

  constructor(env, catalogService, storageRepo) {
    this.env = env || {};
    this.catalogService = catalogService;
    this.storageRepo = storageRepo;
  }

  /**
   * Multi-stage model classifier and scorer for `/v1beta/models` entries (ported from PackTrack):
   *  1. Rejects non-Gemini families (`gemma-*`, `lyria-*`, `imagen-*`, `veo-*`, `aqa`, `text-embedding-*`)
   *  2. Rejects non-text / specialized media models (`-image`, `nano-banana`, `omni`, `transcribe`, `tts`, `live`, `translate`, `robotics`, `computer-use`)
   *  3. Rejects legacy/deprecated `< 3.0` generations (`2.5`, `2.0`, `1.5`, `1.0`)
   *  4. Ranks by `(Tier Class → Release Stability → Major.Minor Version)`:
   *     - Tier 3 (Fast Structured Text Primary — Best Free Tier Quota): `flash` (non-lite)
   *     - Tier 2 (Fast Structured Text Secondary — Separate Free Tier Quota): `flash-lite`
   *     - Tier 1 (Heavy Reasoning Fallback): `pro`, `argon`, `ultra`
   */
  static scoreGeminiModelId(rawId, metadata = null) {
    const id = String(rawId || "").replace(/^models\//, "").trim().toLowerCase();
    if (!id.startsWith("gemini-")) return -1;

    // Stage 1: Exclude specialized media/audio/agent/embedding models
    if (
      /image|banana|omni|transcribe|tts|audio|video|music|lyria|veo|imagen|embedding|aqa|learnlm|robotics|computer-use|deep-research|antigravity|translate|thinking|live|vision|customtools/i.test(
        id
      )
    ) {
      return -1;
    }

    // Stage 2: Check metadata description/methods if full Model resource object was passed
    if (metadata && typeof metadata === "object") {
      if (
        Array.isArray(metadata.supportedGenerationMethods) &&
        !metadata.supportedGenerationMethods.includes("generateContent")
      ) {
        return -1;
      }
      const desc = String(metadata.description || "").toLowerCase();
      if (/shut down|deprecated|text-to-speech|speech-to-text|image generation|video generation/i.test(desc)) {
        return -1;
      }
      if (
        typeof metadata.outputTokenLimit === "number" &&
        metadata.outputTokenLimit > 0 &&
        metadata.outputTokenLimit < 2048
      ) {
        return -1;
      }
    }

    // Stage 3: Identify tier class (flash > flash-lite > pro/argon/ultra)
    let tierScore = 0;
    if (id.includes("flash-lite") || id.includes("lite")) {
      tierScore = 20_000;
    } else if (id.includes("flash")) {
      tierScore = 30_000;
    } else if (id.includes("pro") || id.includes("argon") || id.includes("ultra")) {
      tierScore = 10_000;
    } else {
      return -1;
    }

    // Stage 4: Parse version or rolling `-latest` alias; reject legacy `< 3.0` models
    let versionScore = 0;
    const verMatch = id.match(
      /^gemini-(\d+)(?:\.(\d+))?-(?:flash-lite|flash|pro|argon|ultra)(?:$|-[a-z0-9-]+$)/
    );
    if (verMatch) {
      const major = parseInt(verMatch[1], 10) || 0;
      const minor = parseInt(verMatch[2] ?? "0", 10) || 0;
      if (major < 3) return -1;
      versionScore = major * 100 + minor * 10;
    } else if (
      id === "gemini-flash-latest" ||
      id === "gemini-flash-lite-latest" ||
      id === "gemini-pro-latest"
    ) {
      versionScore = 375;
    } else {
      return -1;
    }

    // Stage 5: Stability weight (Stable GA > Rolling `-latest` > Pinned `-001` > `-preview` > `-exp`)
    let stabilityScore = 0;
    if (id.includes("exp") || id.includes("experimental")) {
      stabilityScore = 1000;
    } else if (id.includes("preview")) {
      stabilityScore = 2000;
    } else if (id.endsWith("-latest")) {
      stabilityScore = 4500;
    } else if (/^gemini-\d+(?:\.\d+)?-(?:flash-lite|flash|pro|argon|ultra)$/.test(id)) {
      stabilityScore = 5000;
    } else {
      stabilityScore = 4000;
    }

    return tierScore + stabilityScore + versionScore;
  }

  /**
   * Ranks a list of model metadata objects from `/v1beta/models` (or raw model ID strings)
   * from best/newest to fallback, and merges with `DEFAULT_MODEL_CASCADE` for resilience.
   */
  static rankModelsFromList(modelsList = []) {
    const scored = [];
    for (const entry of modelsList || []) {
      const rawName = typeof entry === "string" ? entry : entry?.name || entry?.baseModelId || "";
      const id = String(rawName).replace(/^models\//, "").trim();
      if (!id) continue;
      const metadata = typeof entry === "object" ? entry : null;
      const s = GeminiAgentService.scoreGeminiModelId(id, metadata);
      if (s > 0) {
        scored.push({ id, score: s });
      }
    }

    scored.sort((a, b) => b.score - a.score);

    const cascade = [];
    const seen = new Set();
    const pushUnique = (modelId) => {
      const clean = String(modelId || "").replace(/^models\//, "").trim();
      if (clean && !seen.has(clean)) {
        seen.add(clean);
        cascade.push(clean);
      }
    };

    if (GeminiAgentService._lastWorkingModel) {
      pushUnique(GeminiAgentService._lastWorkingModel);
    }
    for (const item of scored) {
      pushUnique(item.id);
    }
    for (const fallbackId of GeminiAgentService.DEFAULT_MODEL_CASCADE) {
      pushUnique(fallbackId);
    }
    return cascade;
  }

  /**
   * Dynamically discovers available Gemini models from `/v1beta/models` (cached for 1 hour)
   * so newly released models (e.g. `gemini-4.3-flash`, `gemini-3.8-flash`) are automatically prioritized.
   */
  static async resolveModelCascade(geminiApiKey, fetchImpl = fetch) {
    const now = Date.now();
    if (
      GeminiAgentService._cachedCascade &&
      GeminiAgentService._cachedCascade.length > 0 &&
      now - GeminiAgentService._cachedCascadeAt < 3600_000
    ) {
      return GeminiAgentService.rankModelsFromList(GeminiAgentService._cachedCascade);
    }

    try {
      const listUrl = `https://generativelanguage.googleapis.com/v1beta/models?key=${encodeURIComponent(
        String(geminiApiKey).trim()
      )}`;
      const resp = await fetchImpl(listUrl, { method: "GET" });
      if (resp.ok) {
        const data = await resp.json();
        if (Array.isArray(data?.models) && data.models.length > 0) {
          const ranked = GeminiAgentService.rankModelsFromList(data.models);
          GeminiAgentService._cachedCascade = ranked;
          GeminiAgentService._cachedCascadeAt = now;
          return ranked;
        }
      }
    } catch (_) {
      // Ignore discovery failure and use default cascade
    }
    return GeminiAgentService.rankModelsFromList([]);
  }

  extractLocalFallback(promptText, catalog) {
    const visited = [];
    const bucket_list = [];
    const unvisited = [];
    const parentCats = new Set([
      "country",
      "territory",
      "us_state",
      "indian_state",
      "canadian_province",
    ]);
    const leafCatalog = catalog.filter((p) => !parentCats.has(p.category));
    const urlStrippedText = String(promptText || "").replace(/https?:\/\/\S+/gi, " ");
    const clauses = urlStrippedText.split(/[.;\n]+/);

    for (const rawClause of clauses) {
      const cl = rawClause.toLowerCase();
      if (!cl.trim()) continue;

      let target = visited;
      if (
        cl.includes("bucket") ||
        cl.includes("want to") ||
        cl.includes("plan to") ||
        cl.includes("wish")
      ) {
        target = bucket_list;
      } else if (
        cl.includes("remove") ||
        cl.includes("clear") ||
        cl.includes("unvisited") ||
        cl.includes("delete") ||
        cl.includes("haven't")
      ) {
        target = unvisited;
      }

      if (cl.includes("mighty 5")) {
        target.push(...(GEMINI_CONFIG.mighty_five_parks || []));
      }

      for (const [alias, id] of Object.entries(ALIASES)) {
        if (alias.length >= 3 && !id.startsWith("country:") && !id.startsWith("us_state:") && !id.startsWith("in_state:")) {
          const escaped = alias.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
          if (new RegExp(`\\b${escaped}\\b`, "i").test(cl)) {
            target.push(id);
          }
        }
      }

      const baseNameCandidates = new Map();
      for (const item of leafCatalog) {
        if (item.category === "airport" && item.iata_code) {
          const iataRegex = new RegExp(`\\b${item.iata_code}\\b`);
          if (iataRegex.test(rawClause)) {
            target.push(item.id);
            continue;
          }
        }
        const nm = item.name.toLowerCase();
        const escapedNm = nm.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        const baseNm = nm.replace(/,\s*[a-z]{2}$/i, "").trim();
        if (nm.length >= 3 && new RegExp(`\\b${escapedNm}\\b`, "i").test(cl)) {
          if (nm !== baseNm) {
            // Exact match including state suffix (e.g. "Portland, OR")
            target.push(item.id);
          } else {
            const prev = baseNameCandidates.get(baseNm);
            if (!prev || (Number(item.population || 0) > Number(prev.population || 0))) {
              baseNameCandidates.set(baseNm, item);
            }
          }
        } else if (
          baseNm.length >= 4 &&
          new RegExp(`\\b${baseNm.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "i").test(cl)
        ) {
          const prev = baseNameCandidates.get(baseNm);
          if (!prev || (Number(item.population || 0) > Number(prev.population || 0))) {
            baseNameCandidates.set(baseNm, item);
          }
        }
      }
      for (const bestItem of baseNameCandidates.values()) {
        target.push(bestItem.id);
      }

      // Also check comma-separated tokens for direct resolution
      const tokens = rawClause
        .replace(/^(i\s+visited|visited|been\s+to|went\s+to|want\s+to\s+visit|add|mark)\s+/i, "")
        .split(/\s*(?:,|\band\b|&)\s*/i)
        .map((t) => t.trim())
        .filter((t) => t.length >= 3);
      for (const tok of tokens) {
        const res = this.catalogService.resolvePlace(leafCatalog, tok);
        if (res && !parentCats.has(res.category)) {
          target.push(res.id);
        }
      }
    }

    return {
      visited: [...new Set(visited)],
      bucket_list: [...new Set(bucket_list)],
      unvisited: [...new Set(unvisited)],
    };
  }

  _parseWanderlogHtmlForPlaces(html) {
    if (!html || typeof html !== "string") return "";
    const extractedChunks = [];

    const decodeEntities = (s) =>
      String(s || "")
        .replace(/&amp;/g, "&")
        .replace(/&quot;/g, '"')
        .replace(/&#39;|&apos;/g, "'")
        .replace(/&lt;/g, "<")
        .replace(/&gt;/g, ">")
        .replace(/\s+/g, " ")
        .trim();

    const isGenericBoilerplate = (txt) => {
      const l = txt.toLowerCase();
      if (!l || l.length < 3) return true;
      return (
        /^wanderlog\b/.test(l) &&
        (l.includes("travel planner") ||
          l.includes("road trip app") ||
          l.includes("vacation planner") ||
          l.includes("plan your next trip"))
      );
    };

    // 1. Check OpenGraph / meta title & description (ignoring generic SPA shell defaults)
    const metaRegex =
      /<meta\s+[^>]*?(?:property|name)=["'](?:og:title|og:description|twitter:title|twitter:description|description)["'][^>]*?content=["']([^"']+)["'][^>]*?>|<meta\s+[^>]*?content=["']([^"']+)["'][^>]*?(?:property|name)=["'](?:og:title|og:description|twitter:title|twitter:description|description)["'][^>]*?>/gi;
    let m;
    while ((m = metaRegex.exec(html)) !== null) {
      const val = decodeEntities(m[1] || m[2] || "");
      if (val && !isGenericBoilerplate(val) && !/log in|sign in|sign up/i.test(val)) {
        extractedChunks.push(val);
      }
    }

    // 2. Recursively inspect embedded JSON inside <script> tags for place/stop objects
    const collectFromJsonNode = (node, outSet, depth = 0) => {
      if (!node || depth > 14 || outSet.size > 250) return;
      if (Array.isArray(node)) {
        for (const item of node) collectFromJsonNode(item, outSet, depth + 1);
        return;
      }
      if (typeof node === "object") {
        const placeName =
          node.placeName ||
          (node.place && (node.place.name || node.place.title)) ||
          ((node.lat !== undefined ||
            node.latitude !== undefined ||
            node.placeId ||
            node.googlePlaceId ||
            node.address ||
            node.formattedAddress) &&
            (node.name || node.title));
        if (typeof placeName === "string" && placeName.trim().length >= 2) {
          const extra = [node.city, node.state, node.country, node.formattedAddress, node.address]
            .filter((x) => typeof x === "string" && x.trim())
            .join(", ");
          outSet.add(extra ? `${placeName.trim()} (${extra})` : placeName.trim());
        }
        if (typeof node.iataCode === "string" && /^[A-Z]{3}$/.test(node.iataCode.trim())) {
          outSet.add(`airport:${node.iataCode.trim()}`);
        }
        for (const v of Object.values(node)) {
          if (v && typeof v === "object") collectFromJsonNode(v, outSet, depth + 1);
        }
      }
    };

    const jsonPlaces = new Set();
    const scriptRegex = /<script\b[^>]*>([\s\S]*?)<\/script>/gi;
    let sm;
    while ((sm = scriptRegex.exec(html)) !== null) {
      const rawScript = (sm[1] || "").trim();
      if (!rawScript || rawScript.length > 1500000) continue;
      const jsonCandidates = [];
      if (rawScript.startsWith("{") || rawScript.startsWith("[")) {
        jsonCandidates.push(rawScript);
      } else {
        const assignMatch = rawScript.match(
          /(?:__NEXT_DATA__|__INITIAL_STATE__|window\.__\w+__)\s*=\s*(\{[\s\S]*\})\s*;?$/
        );
        if (assignMatch && assignMatch[1]) jsonCandidates.push(assignMatch[1]);
      }
      for (const jc of jsonCandidates) {
        try {
          collectFromJsonNode(JSON.parse(jc), jsonPlaces, 0);
        } catch (_) {}
      }
    }
    if (jsonPlaces.size > 0) {
      extractedChunks.push("Itinerary stops: " + Array.from(jsonPlaces).join("; "));
    }

    // 3. Extract visible SSR text (excluding scripts, styles, SVGs, and generic shell copy)
    const bodyText = decodeEntities(
      html
        .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, " ")
        .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, " ")
        .replace(/<svg\b[^>]*>[\s\S]*?<\/svg>/gi, " ")
        .replace(/<noscript\b[^>]*>[\s\S]*?<\/noscript>/gi, " ")
        .replace(/<[^>]+>/g, " ")
    )
      .replace(
        /\b(enable javascript to run this app|you need to enable javascript|wanderlog: travel planner[^.]*|sign in to wanderlog|log in|sign up|get the app)\b/gi,
        " "
      )
      .replace(/\s+/g, " ")
      .trim();

    if (bodyText.length >= 25 && !isGenericBoilerplate(bodyText)) {
      extractedChunks.push(bodyText.slice(0, 12000));
    }

    return extractedChunks.join("\n").trim();
  }

  async extractWanderlogItinerary(rawUrl, apiKey = "") {
    const cleanUrl = String(rawUrl || "").trim();
    const isPrivatePlanUrl = /wanderlog\.com\/plan\//i.test(cleanUrl);
    let extractedText = "";
    let fetchStatus = 0;

    try {
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = controller ? setTimeout(() => controller.abort(), 7000) : null;
      try {
        const res = await fetch(cleanUrl, {
          method: "GET",
          redirect: "follow",
          signal: controller ? controller.signal : undefined,
          headers: {
            "User-Agent":
              "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            Accept: "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
          },
        });
        fetchStatus = res.status;
        if (res.ok) {
          const finalUrl = String(res.url || "");
          if (!/\/login\b|\/signin\b/i.test(finalUrl)) {
            const html = await res.text();
            extractedText = this._parseWanderlogHtmlForPlaces(html);
          }
        }
      } finally {
        if (timer) clearTimeout(timer);
      }
    } catch (_) {
      // Network or timeout error — fall through to clean check below
    }

    // Optional URL-context pass for public Wanderlog links if HTML was a thin client-rendered shell
    if (!extractedText && apiKey && !isPrivatePlanUrl && fetchStatus !== 401 && fetchStatus !== 403 && fetchStatus !== 404) {
      try {
        const cleanKey = String(apiKey).trim();
        const cascade = await GeminiAgentService.resolveModelCascade(cleanKey);
        const modelName = cascade[0] || "gemini-2.5-flash";
        const genUrl = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(
          modelName
        )}:generateContent?key=${encodeURIComponent(cleanKey)}`;
        const urlRes = await fetch(genUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            contents: [
              {
                role: "user",
                parts: [
                  {
                    text: `Read the itinerary page at ${cleanUrl} and list ONLY the actual cities, national parks, UNESCO sites, landmarks, and 3-letter airport IATA codes explicitly present in the trip itinerary. NEVER guess or infer places from words in the URL slug itself. If the page requires login, is a blank JavaScript shell, or you cannot read the actual itinerary stops, reply with ONLY the exact token UNREADABLE_WANDERLOG.`,
                  },
                ],
              },
            ],
            tools: [{ urlContext: {} }],
            generationConfig: { temperature: 0.0 },
          }),
        });
        if (urlRes.ok) {
          const urlData = await urlRes.json();
          const parts = urlData?.candidates?.[0]?.content?.parts || [];
          const txt = parts
            .filter((p) => !p.thought && typeof p.text === "string")
            .map((p) => p.text)
            .join("\n")
            .trim();
          if (txt && !txt.includes("UNREADABLE_WANDERLOG") && txt.length >= 4) {
            extractedText = txt;
          }
        }
      } catch (_) {}
    }

    if (!extractedText) {
      return {
        ok: false,
        error: isPrivatePlanUrl
          ? "Could not read this private Wanderlog '/plan/' link because it requires your Wanderlog login. Set trip sharing to Public ('/view/...'), paste the copied itinerary text directly, upload a screenshot, or click 'Copy Prompt for Gemini / ChatGPT' below!"
          : "Could not read itinerary stops from this Wanderlog link (Wanderlog renders many trips dynamically via client-side JavaScript or login cookies). Copy-paste the itinerary text directly, upload a screenshot, or click 'Copy Prompt for Gemini / ChatGPT' below to generate a ready-to-paste list!",
      };
    }

    return { ok: true, text: extractedText };
  }

  async processPrompt(prompt, options = {}) {
    const apiKey = this.env.GEMINI_API_KEY;
    const imageBase64 = options.image_base64 || "";
    const imageMimeType = options.image_mime_type || "image/jpeg";
    const rawPromptStr = String(prompt || "").trim();

    // Detect Wanderlog link(s) and extract verified page content (or fail cleanly without guessing!)
    const wanderlogMatch = rawPromptStr.match(/https?:\/\/(?:www\.)?wanderlog\.com\/[^\s"'<>]+/i);
    const wanderlogUrl = wanderlogMatch ? wanderlogMatch[0].replace(/[),.;]+$/, "") : "";
    let promptForExtraction = rawPromptStr;

    if (wanderlogUrl) {
      const nonUrlText = rawPromptStr.replace(/https?:\/\/\S+/gi, " ").replace(/\s+/g, " ").trim();
      const wlResult = await this.extractWanderlogItinerary(wanderlogUrl, apiKey);
      if (!wlResult.ok) {
        // Only fail if the user didn't also paste full itinerary text or attach a screenshot alongside the link
        if (nonUrlText.length < 25 && !imageBase64) {
          return {
            error: wlResult.error,
            wanderlog_help: true,
            wanderlog_url: wanderlogUrl,
          };
        }
        promptForExtraction = nonUrlText;
      } else {
        const intentPrefix = /\b(bucket|want\s+to|plan\s+to|upcoming|wishlist)\b/i.test(nonUrlText)
          ? "Bucket list places from Wanderlog itinerary: "
          : "Visited places from Wanderlog itinerary: ";
        promptForExtraction = `${intentPrefix}${nonUrlText ? nonUrlText + "\n" : ""}${wlResult.text}`;
      }
    }

    const effectivePrompt =
      promptForExtraction ||
      (imageBase64
        ? "Scan this flight ticket, boarding pass, or travel itinerary screenshot. Extract every departure, layover, and arrival 3-letter IATA airport code as visited (e.g. 'airport:SFO') and extract the destination cities, national parks, UNESCO sites, and landmarks."
        : "");

    const interactionInput = imageBase64
      ? [
          { type: "text", text: effectivePrompt },
          { type: "image", data: imageBase64, mime_type: imageMimeType },
        ]
      : effectivePrompt;

    let parsed = null;
    let modelUsed = null;
    let lastErrorStatus = null;

    if (apiKey) {
      const cleanKey = String(apiKey).trim();
      const cascade = await GeminiAgentService.resolveModelCascade(cleanKey);
      const userParts = imageBase64
        ? [
            { text: effectivePrompt },
            { inlineData: { mimeType: imageMimeType, data: imageBase64 } },
          ]
        : [{ text: effectivePrompt }];

      for (const modelName of cascade) {
        try {
          // 1. Try standard generateContent endpoint (universal across all /v1beta/models entries)
          const genUrl = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(
            modelName
          )}:generateContent?key=${encodeURIComponent(cleanKey)}`;
          const genRes = await fetch(genUrl, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              systemInstruction: {
                parts: [{ text: GEMINI_CONFIG.system_instruction }],
              },
              contents: [{ role: "user", parts: userParts }],
              generationConfig: {
                temperature: 0.1,
                responseMimeType: "application/json",
                responseSchema: GEMINI_CONFIG.generation_schema,
              },
            }),
          });

          if (genRes.ok) {
            const genData = await genRes.json();
            const textOut =
              genData?.candidates?.[0]?.content?.parts?.[0]?.text || "";
            if (textOut.trim()) {
              parsed = JSON.parse(textOut);
              modelUsed = modelName;
              GeminiAgentService._lastWorkingModel = modelName;
              break;
            }
          } else {
            lastErrorStatus = genRes.status;
          }

          // 2. Fallback to /v1beta/interactions for models supporting the Interactions API
          const res = await fetch(GEMINI_API_ENDPOINT, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "x-goog-api-key": cleanKey,
              "Api-Revision": GEMINI_API_REVISION,
            },
            body: JSON.stringify({
              model: modelName,
              system_instruction: GEMINI_CONFIG.system_instruction,
              input: interactionInput,
              generation_config: {
                temperature: 0.1,
                response_mime_type: "application/json",
                response_schema: GEMINI_CONFIG.generation_schema,
              },
            }),
          });

          if (res.ok) {
            const data = await res.json();
            const textOut =
              (data.outputs || []).find((o) => o.type === "text")?.text || "{}";
            parsed = JSON.parse(textOut);
            modelUsed = modelName;
            GeminiAgentService._lastWorkingModel = modelName;
            break;
          }
          lastErrorStatus = res.status;
        } catch (_) {
          // Continue to next fallback model in cascade
        }
      }
    }

    if (!parsed) {
      const userState = await this.storageRepo.loadUserState();
      const catalog = this.catalogService.getMergedCatalog(userState);
      const fb = this.extractLocalFallback(promptForExtraction, catalog);
      if (fb.visited.length || fb.bucket_list.length || fb.unvisited.length) {
        parsed = {
          ...fb,
          reply: apiKey
            ? "Processed your places list and updated your travel map!"
            : "Processed your places list using the built-in PlacesTracker catalog & geocoder!",
        };
      } else if (!apiKey) {
        return {
          error:
            "Could not match places locally and GEMINI_API_KEY is not set. Add your free key from aistudio.google.com/apikey in Cloudflare Worker Settings -> Variables and Secrets.",
        };
      } else {
        return {
          error: `Gemini API is temporarily experiencing high demand (HTTP ${
            lastErrorStatus || 503
          }). Please try again in a few seconds!`,
        };
      }
    }

    const allMatched = [];
    const summaryAuto = [];
    const summaryUnresolved = [];
    let latestActivityLog = [];

    if (Array.isArray(parsed.visited) && parsed.visited.length > 0) {
      const r = await this.catalogService.markPlaces({
        places: parsed.visited,
        status: "visited",
      });
      allMatched.push(...r.updated);
      summaryAuto.push(...r.auto_propagated);
      summaryUnresolved.push(...(r.unresolved || []));
      if (r.activity_log) latestActivityLog = r.activity_log;
    }
    if (Array.isArray(parsed.bucket_list) && parsed.bucket_list.length > 0) {
      const r = await this.catalogService.markPlaces({
        places: parsed.bucket_list,
        status: "bucket_list",
      });
      allMatched.push(...r.updated);
      summaryUnresolved.push(...(r.unresolved || []));
      if (r.activity_log) latestActivityLog = r.activity_log;
    }
    if (Array.isArray(parsed.unvisited) && parsed.unvisited.length > 0) {
      const r = await this.catalogService.markPlaces({
        places: parsed.unvisited,
        status: "unvisited",
      });
      allMatched.push(...r.updated);
      if (r.activity_log) latestActivityLog = r.activity_log;
    }

    const seenIds = new Set();
    const summaryUpdated = [];
    let alreadyMarkedCount = 0;
    for (const item of allMatched) {
      if (seenIds.has(item.id)) continue;
      seenIds.add(item.id);
      if (item.changed === false) {
        alreadyMarkedCount++;
      } else {
        summaryUpdated.push(item);
      }
    }

    if (wanderlogUrl && !imageBase64 && summaryUpdated.length === 0 && alreadyMarkedCount === 0) {
      return {
        error:
          "Read the Wanderlog page metadata, but could not find specific itinerary stops (Wanderlog renders full stop lists client-side in your browser). Copy-paste the itinerary text directly or click 'Copy Prompt for Gemini / ChatGPT' below!",
        wanderlog_help: true,
        wanderlog_url: wanderlogUrl,
      };
    }

    const replyText = parsed.reply || "Updated your map!";

    return {
      reply: replyText,
      model_used: modelUsed || "local-fallback",
      updated: summaryUpdated,
      already_marked_count: alreadyMarkedCount,
      auto_propagated: summaryAuto,
      unresolved: summaryUnresolved,
      activity_log: latestActivityLog,
    };
  }
}
