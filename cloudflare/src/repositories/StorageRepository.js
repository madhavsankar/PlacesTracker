/**
 * StorageRepository — Multi-Tenant NoSQL Document Persistence Layer.
 * Primary store: Firebase Cloud Firestore (configured via `FIREBASE_PROJECT_ID` env var)
 *   - Default state document: `places_tracker/user_state`
 *   - Per-user state document: `places_tracker/user_state_{userId}`
 *   - Per-place NoSQL collection: `user_places/{docId}` (or `user_places/{userId}__{docId}`)
 * Secondary fallback: Cloudflare Workers KV (`PLACES_KV`) and in-memory state.
 */

import { DEFAULT_FIREBASE_PROJECT_ID, KV_KEY } from "../config/constants.js";

const MEMORY_FALLBACK_BY_USER = {};
const CACHED_SA_TOKENS = new Map();

function base64UrlEncodeBytes(bytes) {
  let bin = "";
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  for (let i = 0; i < arr.length; i++) {
    bin += String.fromCharCode(arr[i]);
  }
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function base64UrlEncodeJson(obj) {
  return base64UrlEncodeBytes(new TextEncoder().encode(JSON.stringify(obj)));
}

function pemToArrayBuffer(pem) {
  const b64 = String(pem || "")
    .replace(/-----BEGIN [A-Z ]+-----/g, "")
    .replace(/-----END [A-Z ]+-----/g, "")
    .replace(/\s+/g, "");
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    bytes[i] = bin.charCodeAt(i);
  }
  return bytes.buffer;
}

export class StorageRepository {
  constructor(env, userId = "default") {
    this.env = env || {};
    this.serviceAccount = StorageRepository.parseServiceAccountJson(
      this.env.FIREBASE_SERVICE_ACCOUNT_JSON || this.env.GOOGLE_SERVICE_ACCOUNT_JSON || ""
    );
    this.firebaseProjectId =
      this.env.FIREBASE_PROJECT_ID ||
      this.serviceAccount?.project_id ||
      DEFAULT_FIREBASE_PROJECT_ID;
    this.setUserId(userId);
  }

  static parseServiceAccountJson(raw) {
    const trimmed = String(raw || "").trim();
    if (!trimmed) return null;
    const tryParse = (str) => {
      try {
        const obj = JSON.parse(str);
        if (obj && typeof obj === "object" && obj.client_email && obj.private_key) {
          return {
            ...obj,
            client_email: String(obj.client_email).trim(),
            private_key: String(obj.private_key).replace(/\\n/g, "\n"),
            token_uri: String(obj.token_uri || "https://oauth2.googleapis.com/token").trim(),
          };
        }
      } catch (_) {}
      return null;
    };
    const direct = tryParse(trimmed);
    if (direct) return direct;
    try {
      const decoded = atob(trimmed.replace(/\s+/g, ""));
      return tryParse(decoded);
    } catch (_) {
      return null;
    }
  }

  async _fetchWithTimeout(
    url,
    options = {},
    timeoutMs = 4500,
    fetchImpl = typeof fetch !== "undefined" ? fetch : null
  ) {
    if (!fetchImpl) {
      throw new Error("No fetch implementation available");
    }
    if (!timeoutMs || timeoutMs <= 0 || typeof setTimeout === "undefined") {
      return fetchImpl(url, options);
    }
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    let timer = null;
    const timeoutPromise = new Promise((_, reject) => {
      timer = setTimeout(() => {
        if (controller) controller.abort();
        reject(new Error("Firestore request timed out"));
      }, timeoutMs);
    });
    try {
      const fetchOpts = controller ? { ...options, signal: controller.signal } : options;
      return await Promise.race([fetchImpl(url, fetchOpts), timeoutPromise]);
    } finally {
      if (timer && typeof clearTimeout !== "undefined") clearTimeout(timer);
    }
  }

  async _getServiceAccountAuthHeaders(fetchImpl = typeof fetch !== "undefined" ? fetch : null) {
    const sa = this.serviceAccount;
    if (!sa || !fetchImpl || typeof crypto === "undefined" || !crypto.subtle) {
      return {};
    }
    const cached = CACHED_SA_TOKENS.get(sa.client_email);
    if (cached && cached.expiresAtMs > Date.now()) {
      return { Authorization: `Bearer ${cached.accessToken}` };
    }
    try {
      const nowSec = Math.floor(Date.now() / 1000);
      const header = { alg: "RS256", typ: "JWT" };
      if (sa.private_key_id) {
        header.kid = String(sa.private_key_id);
      }
      const claims = {
        iss: sa.client_email,
        sub: sa.client_email,
        aud: sa.token_uri,
        scope: "https://www.googleapis.com/auth/datastore",
        iat: nowSec,
        exp: nowSec + 3600,
      };
      const signingInput = `${base64UrlEncodeJson(header)}.${base64UrlEncodeJson(claims)}`;
      const cryptoKey = await crypto.subtle.importKey(
        "pkcs8",
        pemToArrayBuffer(sa.private_key),
        { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
        false,
        ["sign"]
      );
      const sigBuf = await crypto.subtle.sign(
        "RSASSA-PKCS1-v1_5",
        cryptoKey,
        new TextEncoder().encode(signingInput)
      );
      const assertion = `${signingInput}.${base64UrlEncodeBytes(sigBuf)}`;
      const body = `grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer&assertion=${encodeURIComponent(assertion)}`;
      const resp = await this._fetchWithTimeout(
        sa.token_uri,
        {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body,
        },
        4000,
        fetchImpl
      );
      if (!resp.ok) return {};
      const tokenData = await resp.json();
      const accessToken = String(tokenData?.access_token || "").trim();
      if (!accessToken) return {};
      const expiresInSec = Math.max(60, Number(tokenData?.expires_in || 3600) - 300);
      CACHED_SA_TOKENS.set(sa.client_email, {
        accessToken,
        expiresAtMs: Date.now() + expiresInSec * 1000,
      });
      return { Authorization: `Bearer ${accessToken}` };
    } catch (_) {
      return {};
    }
  }

  setUserId(rawUserId) {
    const cleaned = String(rawUserId || "")
      .trim()
      .toLowerCase()
      .replace(/@[a-z0-9.-]+\.[a-z]{2,}$/i, "")
      .replace(/^([a-z0-9._-]+)_[a-z0-9-]+\.[a-z]{2,}$/i, "$1")
      .replace(/[^a-z0-9_.-]/g, "_")
      .slice(0, 64);
    this.userId = cleaned && cleaned !== "default" ? cleaned : "default";
  }

  getStateDocName() {
    return this.userId === "default" ? "user_state" : `user_state_${this.userId}`;
  }

  getKvKey() {
    return this.userId === "default" ? KV_KEY : `${KV_KEY}:${this.userId}`;
  }

  getFirestoreBaseUrl() {
    return `https://firestore.googleapis.com/v1/projects/${this.firebaseProjectId}/databases/(default)/documents`;
  }

  async loadUserState() {
    const stateDoc = this.getStateDocName();
    // 1. Firebase Cloud Firestore (Primary NoSQL Document DB via IAM Service Account)
    if (this.firebaseProjectId) {
      try {
        const authHeaders = await this._getServiceAccountAuthHeaders();
        const url = `${this.getFirestoreBaseUrl()}/places_tracker/${stateDoc}`;
        const res = await this._fetchWithTimeout(url, { method: "GET", headers: { ...authHeaders } }, 4000);
        if (res.ok) {
          const doc = await res.json();
          const jsonStr = doc.fields?.payload?.stringValue;
          if (jsonStr) {
            const parsed = JSON.parse(jsonStr);
            return {
              places: parsed.places || {},
              custom_catalog: parsed.custom_catalog || [],
              activity_log: parsed.activity_log || [],
            };
          }
        } else if (res.status === 404 && this.userId !== "default") {
          return { places: {}, custom_catalog: [], activity_log: [] };
        }
      } catch (_) {
        // Fall through to KV or memory fallback
      }
    }

    // 2. Cloudflare Workers KV (Optional secondary store)
    if (this.env.PLACES_KV) {
      const raw = await this.env.PLACES_KV.get(this.getKvKey(), "json");
      if (raw && typeof raw === "object") {
        return {
          places: raw.places || {},
          custom_catalog: raw.custom_catalog || [],
          activity_log: raw.activity_log || [],
        };
      }
    }

    return MEMORY_FALLBACK_BY_USER[this.userId] || { places: {}, custom_catalog: [], activity_log: [] };
  }

  async saveUserState(state, changedItems = []) {
    MEMORY_FALLBACK_BY_USER[this.userId] = state;
    const stateDoc = this.getStateDocName();

    if (this.firebaseProjectId) {
      try {
        const authHeaders = await this._getServiceAccountAuthHeaders();
        const now = new Date().toISOString();
        const baseUrl = this.getFirestoreBaseUrl();
        const writes = [
          this._fetchWithTimeout(
            `${baseUrl}/places_tracker/${stateDoc}`,
            {
              method: "PATCH",
              headers: { "Content-Type": "application/json", ...authHeaders },
              body: JSON.stringify({
                fields: {
                  userId: { stringValue: this.userId },
                  payload: { stringValue: JSON.stringify(state) },
                  trackedCount: { integerValue: String(Object.keys(state.places || {}).length) },
                  updatedAt: { stringValue: now },
                },
              }),
            },
            4500
          ),
        ];

        // Sync individual NoSQL documents inside `user_places/{docId}` for small incremental updates
        // (Skip per-item subrequests on bulk CSV imports so we never exceed Cloudflare's 50-subrequest limit)
        if (changedItems.length <= 15) {
          for (const item of changedItems) {
            const baseDocId = String(item.id).replace(/[^a-zA-Z0-9_-]/g, "_");
            const docId = this.userId === "default" ? baseDocId : `${this.userId}__${baseDocId}`;
            const docUrl = `${baseUrl}/user_places/${docId}`;
            if (item.status === "unvisited") {
              writes.push(
                this._fetchWithTimeout(docUrl, { method: "DELETE", headers: { ...authHeaders } }, 4500)
              );
            } else {
              writes.push(
                this._fetchWithTimeout(
                  docUrl,
                  {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json", ...authHeaders },
                    body: JSON.stringify({
                      fields: {
                        user_id: { stringValue: this.userId },
                        place_id: { stringValue: item.id },
                        name: { stringValue: item.name || "" },
                        category: { stringValue: item.category || "" },
                        flag_emoji: { stringValue: item.flag_emoji || "🌍" },
                        status: { stringValue: item.status || "visited" },
                        is_favorite: { booleanValue: Boolean(item.is_favorite) },
                        updated_at: { stringValue: now },
                      },
                    }),
                  },
                  4500
                )
              );
            }
          }
        }

        await Promise.allSettled(writes);
      } catch (_) {
        // Ignore network errors and persist to fallback
      }
    }

    if (this.env.PLACES_KV) {
      await this.env.PLACES_KV.put(this.getKvKey(), JSON.stringify(state));
    }
  }
}

