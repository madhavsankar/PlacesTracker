"""Comprehensive Unit Tests, Evals, and Android/UI Regression Suite for PlacesTracker."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


def run_js_eval(js_code: str) -> dict:
    """Executes JavaScript code via a temp file in JavaScriptCore (macOS) or Node.js (Linux/CI) and parses the final JSON line."""
    node_bin = shutil.which("node")
    jsc_bin = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
    with tempfile.NamedTemporaryFile(mode="w", suffix=".js", encoding="utf-8", delete=False) as tmp:
        tmp.write(js_code)
        tmp_path = tmp.name

    try:
        if node_bin:
            cmd = [node_bin, tmp_path]
        elif os.path.exists(jsc_bin):
            cmd = [jsc_bin, tmp_path]
        else:
            raise RuntimeError("Neither node nor JavaScriptCore (jsc) found to run JS evals")

        proc = subprocess.run(cmd, cwd=ROOT_DIR, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise AssertionError(
                f"JS eval exited with code {proc.returncode}.\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        lines = [line.strip() for line in proc.stdout.strip().splitlines() if line.strip()]
        if not lines:
            raise AssertionError(f"JS eval produced no output. stderr: {proc.stderr}")
        parsed = json.loads(lines[-1])
        if isinstance(parsed, dict) and "error" in parsed:
            raise AssertionError(f"JS eval threw exception: {parsed['error']}\n{parsed.get('stack', '')}")
        return parsed
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def build_catalog_js_bundle() -> str:
    """Bundles constants.js, CatalogData.js, CatalogService.js, and GeminiAgentService.js for standalone JS execution."""
    constants_path = os.path.join(ROOT_DIR, "cloudflare", "src", "config", "constants.js")
    catalog_data_path = os.path.join(ROOT_DIR, "cloudflare", "src", "data", "CatalogData.js")
    catalog_service_path = os.path.join(ROOT_DIR, "cloudflare", "src", "services", "CatalogService.js")
    gemini_service_path = os.path.join(ROOT_DIR, "cloudflare", "src", "services", "GeminiAgentService.js")

    def clean_esm(src: str) -> str:
        src = re.sub(r"^\s*import\s+[\s\S]*?from\s+['\"][^'\"]+['\"];?\s*$", "", src, flags=re.MULTILINE)
        src = re.sub(r"\bexport\s+(const|let|var|function|class)\b", r"\1", src)
        return src

    with open(constants_path, "r", encoding="utf-8") as f:
        c_src = clean_esm(f.read())
    with open(catalog_data_path, "r", encoding="utf-8") as f:
        d_src = clean_esm(f.read())
    with open(catalog_service_path, "r", encoding="utf-8") as f:
        s_src = clean_esm(f.read())
    with open(gemini_service_path, "r", encoding="utf-8") as f:
        g_src = clean_esm(f.read())

    return "\n".join([d_src, c_src, s_src, g_src])


class TestPlacesTrackerSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js_bundle = build_catalog_js_bundle()

    def test_01_catalog_integrity_and_airport_landmark_unesco_coverage(self):
        """Eval: Verifies all catalog JSON files, 655+ US commercial airports, split landmarks, and UNESCO sites."""
        catalog_dir = os.path.join(ROOT_DIR, "data", "catalog")
        catalog_files = [
            "countries.json",
            "us_states.json",
            "indian_states.json",
            "canadian_provinces.json",
            "cities.json",
            "national_parks.json",
            "unesco_sites.json",
            "world_wonders.json",
            "airports.json",
        ]
        seen_ids = set()
        by_file = {}

        for fname in catalog_files:
            fpath = os.path.join(catalog_dir, fname)
            self.assertTrue(os.path.exists(fpath), f"Missing catalog file: {fname}")
            with open(fpath, "r", encoding="utf-8") as f:
                items = json.load(f)
            self.assertIsInstance(items, list)
            self.assertGreater(len(items), 0, f"Empty catalog file: {fname}")
            by_file[fname] = items

            for item in items:
                pid = item.get("id")
                self.assertTrue(pid, f"Missing id in {fname}: {item}")
                self.assertNotIn(pid, seen_ids, f"Duplicate catalog ID '{pid}' in {fname}")
                seen_ids.add(pid)
                self.assertIsInstance(item.get("lat"), (int, float), f"Invalid lat for {pid}")
                self.assertIsInstance(item.get("lng"), (int, float), f"Invalid lng for {pid}")

        # 1. Verify all 655+ US & US-territory scheduled commercial passenger airports exist
        airports = by_file["airports.json"]
        us_airports = [a for a in airports if a.get("country_code") in {"US", "PR", "VI", "GU", "AS", "MP"}]
        self.assertGreaterEqual(len(airports), 830, "Expected at least 830 global commercial airports")
        self.assertGreaterEqual(len(us_airports), 650, "Expected at least 650 US commercial passenger airports")
        iata_codes = {a.get("iata_code") for a in airports}
        for required_iata in ["SEA", "PAE", "SFO", "STS", "PHX", "AZA", "CLT", "USA", "JFK", "LAX", "ORD", "BLR", "DEL", "BKK"]:
            self.assertIn(required_iata, iata_codes, f"Missing commercial airport IATA code: {required_iata}")

        # 2. Verify standalone landmarks split from combined '&' entries & Indian temples exist in world_wonders.json
        wonder_names = {w["name"] for w in by_file["world_wonders.json"]}
        for required_landmark in [
            "Golden Gate Bridge",
            "Lombard Street, CA",
            "Tower Bridge",
            "Big Ben",
            "Space Needle",
            "Hollywood Sign",
            "Meenakshi Amman Temple",
            "Kapaleeshwarar Temple",
        ]:
            self.assertIn(required_landmark, wonder_names, f"Missing standalone landmark: {required_landmark}")

        # 3. Verify South/Southeast Asian & recent UNESCO sites exist in unesco_sites.json
        unesco_text = " | ".join(u["name"] for u in by_file["unesco_sites.json"]).lower()
        for required_unesco in [
            "mahabalipuram",
            "hoysala",
            "pattadakal",
            "maratha",
            "bagan",
            "prambanan",
            "ayutthaya",
            "sukhothai",
            "sigiriya",
            "galle",
        ]:
            self.assertIn(required_unesco, unesco_text, f"Missing UNESCO site matching '{required_unesco}'")

    def test_02_eval_csv_import_export_and_places_been_compatibility(self):
        """Eval: Verifies Places Been semicolon CSV import (append & override), O(1) speed, and round-trip export."""
        harness = (
            self.js_bundle
            + """
        (async () => {
          let state = { places: {}, custom_catalog: [], activity_log: [] };
          const mockRepo = {
            loadUserState: async () => state,
            saveUserState: async (nextState) => { state = nextState; }
          };
          const svc = new CatalogService(mockRepo);

          const samplePlacesBeenCsv = [
            'lat;lon;country;city;been',
            '47.6062;-122.3321;"us";"Seattle";"been"',
            '47.4489;-122.3093;"us";"Seattle Tacoma Intl";"been"',
            '47.9063;-122.2816;"us";"Snohomish County (Paine Field)";"been"',
            '37.8199;-122.4783;"us";"Golden Gate Bridge";"been"',
            '37.8021;-122.4187;"us";"Lombard Street";"been"',
            '15.3350;76.4600;"in";"Hampi (Group of Monuments at Hampi)";"been"',
            '12.6165;80.1927;"in";"Mahabalipuram";"been"',
            '18.6298;73.7997;"in";"Pimpri";"been"',
            '13.7563;100.5018;"th";"Bangkok";"want"',
            '14.3532;100.5684;"th";"Ayutthaya (Historic City of Ayutthaya)";"want"'
          ].join('\\n');

          const t0 = Date.now();
          const appendRes = await svc.importCsv(samplePlacesBeenCsv, 'append');
          const elapsedMs = Date.now() - t0;

          const mergedAfterAppend = svc.getMergedCatalog(state);
          const byId = Object.fromEntries(mergedAfterAppend.map(p => [p.id, p]));

          const exportedCsv = svc.exportCsv(mergedAfterAppend);

          // Test Override mode with a smaller CSV
          const overrideCsv = [
            'lat;lon;country;city;been',
            '35.6762;139.6503;"jp";"Tokyo";"been"'
          ].join('\\n');
          const overrideRes = await svc.importCsv(overrideCsv, 'override');
          const mergedAfterOverride = svc.getMergedCatalog(state);
          const byIdOverride = Object.fromEntries(mergedAfterOverride.map(p => [p.id, p]));

          const out = JSON.stringify({
            elapsedMs,
            appendRes,
            exportedCsvLines: exportedCsv.split('\\n').length,
            usStatusAfterAppend: byId['country:US'] ? byId['country:US'].status : null,
            waStatusAfterAppend: byId['us_state:WA'] ? byId['us_state:WA'].status : null,
            inStatusAfterAppend: byId['country:IN'] ? byId['country:IN'].status : null,
            thStatusAfterAppend: byId['country:TH'] ? byId['country:TH'].status : null,
            overrideRes,
            usStatusAfterOverride: byIdOverride['country:US'] ? byIdOverride['country:US'].status : null,
            jpStatusAfterOverride: byIdOverride['country:JP'] ? byIdOverride['country:JP'].status : null
          });
          if (typeof console !== 'undefined' && console.log) console.log(out);
          else if (typeof print !== 'undefined') print(out);
        })().catch(e => {
          const errOut = JSON.stringify({ error: String(e), stack: e && e.stack });
          if (typeof console !== 'undefined' && console.log) console.log(errOut);
          else if (typeof print !== 'undefined') print(errOut);
        });
        """
        )
        res = run_js_eval(harness)
        self.assertLess(res["elapsedMs"], 500, "CSV import should complete in < 500ms via _buildCsvIndex")
        self.assertEqual(res["appendRes"]["unresolved"], [])
        self.assertEqual(res["appendRes"]["visited_count"], 8)
        self.assertEqual(res["appendRes"]["bucket_count"], 2)
        self.assertEqual(res["usStatusAfterAppend"], "visited")
        self.assertEqual(res["waStatusAfterAppend"], "visited")
        self.assertEqual(res["inStatusAfterAppend"], "visited")
        self.assertEqual(res["thStatusAfterAppend"], "bucket_list")
        self.assertGreaterEqual(res["exportedCsvLines"], 11)

        # Verify Override mode cleared US/IN/TH and only kept Japan
        self.assertEqual(res["overrideRes"]["mode"], "override")
        self.assertGreaterEqual(res["overrideRes"]["deleted_total"], 10)
        self.assertEqual(res["overrideRes"]["added_total"], 1)
        self.assertEqual(res["usStatusAfterOverride"], "unvisited")
        self.assertEqual(res["jpStatusAfterOverride"], "visited")

    def test_03_eval_parent_region_rollup_and_airport_layover_exclusion(self):
        """Eval: Verifies airports never mark countries/states as visited, while leaf cities/sights auto-propagate."""
        harness = (
            self.js_bundle
            + """
        (async () => {
          let state = { places: {}, custom_catalog: [], activity_log: [] };
          const mockRepo = {
            loadUserState: async () => state,
            saveUserState: async (nextState) => { state = nextState; }
          };
          const svc = new CatalogService(mockRepo);

          // 1. Mark only Dubai Airport (DXB) and Seattle Airport (SEA) as visited
          await svc.markPlaces({ places: ['airport:dxb', 'airport:sea'], status: 'visited' });
          let merged = svc.getMergedCatalog(state);
          let byId = Object.fromEntries(merged.map(p => [p.id, p]));
          const aeAfterAirportOnly = byId['country:AE'].status;
          const usAfterAirportOnly = byId['country:US'].status;
          const waAfterAirportOnly = byId['us_state:WA'].status;

          // 2. Mark Mount Rainier National Park as visited -> WA and US become visited
          await svc.markPlaces({ places: ['Mount Rainier National Park'], status: 'visited' });
          merged = svc.getMergedCatalog(state);
          byId = Object.fromEntries(merged.map(p => [p.id, p]));
          const usAfterPark = byId['country:US'].status;
          const waAfterPark = byId['us_state:WA'].status;

          // 3. Unmark Mount Rainier National Park -> WA and US revert to unvisited (even though SEA airport is still visited)
          await svc.markPlaces({ places: ['Mount Rainier National Park'], status: 'unvisited' });
          merged = svc.getMergedCatalog(state);
          byId = Object.fromEntries(merged.map(p => [p.id, p]));
          const usAfterUnmark = byId['country:US'].status;
          const waAfterUnmark = byId['us_state:WA'].status;

          const out = JSON.stringify({
            aeAfterAirportOnly,
            usAfterAirportOnly,
            waAfterAirportOnly,
            usAfterPark,
            waAfterPark,
            usAfterUnmark,
            waAfterUnmark
          });
          if (typeof console !== 'undefined' && console.log) console.log(out);
          else if (typeof print !== 'undefined') print(out);
        })().catch(e => {
          const errOut = JSON.stringify({ error: String(e), stack: e && e.stack });
          if (typeof console !== 'undefined' && console.log) console.log(errOut);
          else if (typeof print !== 'undefined') print(errOut);
        });
        """
        )
        res = run_js_eval(harness)
        self.assertEqual(res["aeAfterAirportOnly"], "unvisited")
        self.assertEqual(res["usAfterAirportOnly"], "unvisited")
        self.assertEqual(res["waAfterAirportOnly"], "unvisited")
        self.assertEqual(res["usAfterPark"], "visited")
        self.assertEqual(res["waAfterPark"], "visited")
        self.assertEqual(res["usAfterUnmark"], "unvisited")
        self.assertEqual(res["waAfterUnmark"], "unvisited")

    def test_04_eval_gemini_model_cascade_and_local_nlp_fallback(self):
        """Eval: Verifies GeminiAgentService model ranking, non-text filtering, and local NLP place extraction."""
        harness = (
            self.js_bundle
            + """
        (() => {
          const mockModels = [
            { name: 'models/text-embedding-004', supportedGenerationMethods: ['embedContent'] },
            { name: 'models/gemma-4-31b-it', supportedGenerationMethods: ['generateContent'] },
            { name: 'models/gemini-3.8-flash-tts', supportedGenerationMethods: ['generateContent'] },
            { name: 'models/gemini-3.1-flash-image', supportedGenerationMethods: ['generateContent'] },
            { name: 'models/gemini-2.5-flash', supportedGenerationMethods: ['generateContent'] },
            { name: 'models/gemini-4-argon', supportedGenerationMethods: ['generateContent'] },
            { name: 'models/gemini-3.2-flash-lite', supportedGenerationMethods: ['generateContent'] },
            { name: 'models/gemini-4.3-flash', supportedGenerationMethods: ['generateContent'] }
          ];
          const ranked = GeminiAgentService.rankModelsFromList(mockModels);

          const svc = new CatalogService({});
          const agent = new GeminiAgentService({}, svc, {});
          const catalog = svc.getMergedCatalog({ places: {}, custom_catalog: [] });
          const extracted = agent.extractLocalFallback(
            'I visited Seattle, Mount Rainier National Park, and Taj Mahal. I want to visit Banff National Park.',
            catalog
          );

          const out = JSON.stringify({
            firstModel: ranked[0],
            ranked,
            extracted
          });
          if (typeof console !== 'undefined' && console.log) console.log(out);
          else if (typeof print !== 'undefined') print(out);
        })();
        """
        )
        res = run_js_eval(harness)
        self.assertEqual(res["firstModel"], "gemini-4.3-flash")
        for forbidden in [
            "text-embedding-004",
            "gemma-4-31b-it",
            "gemini-3.8-flash-tts",
            "gemini-3.1-flash-image",
            "gemini-2.5-flash",
        ]:
            self.assertNotIn(forbidden, res["ranked"])
        self.assertLess(res["ranked"].index("gemini-4.3-flash"), res["ranked"].index("gemini-3.2-flash-lite"))
        self.assertLess(res["ranked"].index("gemini-3.2-flash-lite"), res["ranked"].index("gemini-4-argon"))

        visited_extracted = " ".join(res["extracted"]["visited"]).lower()
        bucket_extracted = " ".join(res["extracted"]["bucket_list"]).lower()
        self.assertIn("seattle", visited_extracted)
        self.assertIn("rainier", visited_extracted)
        self.assertIn("taj_mahal", visited_extracted)
        self.assertIn("banff", bucket_extracted)

    def test_05_eval_ui_and_android_app_first_regressions(self):
        """Eval: Verifies build sync, mobile logo bar, visited default, no pull-to-refresh, Gemini drawer, and Back navigation."""
        template_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "template.html")
        styles_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "styles.css")
        app_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "app.js")
        webapp_view_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "WebAppView.js")
        storage_repo_path = os.path.join(ROOT_DIR, "cloudflare", "src", "repositories", "StorageRepository.js")
        main_activity_path = os.path.join(
            ROOT_DIR, "android", "app", "src", "main", "java", "com", "placestracker", "app", "MainActivity.kt"
        )
        manifest_path = os.path.join(ROOT_DIR, "android", "app", "src", "main", "AndroidManifest.xml")

        with open(template_path, "r", encoding="utf-8") as f:
            template_html = f.read()
        with open(styles_path, "r", encoding="utf-8") as f:
            styles_css = f.read()
        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()
        with open(webapp_view_path, "r", encoding="utf-8") as f:
            webapp_view_js = f.read()
        with open(storage_repo_path, "r", encoding="utf-8") as f:
            storage_repo_js = f.read()
        with open(main_activity_path, "r", encoding="utf-8") as f:
            main_activity_kt = f.read()
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest_xml = f.read()

        # 1. Pull-to-refresh must remain removed
        self.assertNotIn("pull-refresh-indicator", template_html)
        self.assertNotIn("setupPullToRefresh", app_js)

        # 2. Home status filter must default to Unvisited Only
        self.assertIn('<option value="unvisited" selected>Unvisited Only</option>', template_html)
        self.assertIn("document.getElementById('home-status-filter').value) ||\n      'unvisited'", app_js)

        # 3. Top 3-column category bar must show only logos + counts on mobile (hidden sm:inline for text)
        self.assertIn('<span class="hidden sm:inline font-medium text-slate-300 truncate">Cities</span>', template_html)
        self.assertIn('<span class="hidden sm:inline font-medium text-slate-300 truncate">UNESCO &amp; Sights</span>', template_html)
        self.assertIn('<span class="hidden sm:inline font-medium text-slate-300 truncate">Airports</span>', template_html)

        # 4. Gemini AI Logger must be a standalone hamburger drawer section (#view-gemini)
        self.assertIn("app.openSection('gemini')", template_html)
        self.assertIn('id="view-gemini"', template_html)
        self.assertIn("gemini: 'view-gemini'", app_js)

        # 5. StorageRepository must cap per-item Firestore subrequests during bulk CSV imports
        self.assertIn("changedItems.length <= 15", storage_repo_js)

        # 6. Android MainActivity & AndroidManifest best-practice checks
        self.assertIn("PlacesAndroidAuth", main_activity_kt)
        self.assertIn("window.app.handleBackAction", main_activity_kt)
        self.assertIn("onGeolocationPermissionsShowPrompt", main_activity_kt)
        self.assertIn('type = "*/*"', main_activity_kt)
        self.assertIn("Intent.CATEGORY_OPENABLE", main_activity_kt)
        self.assertIn('android:windowSoftInputMode="adjustResize"', manifest_xml)
        self.assertIn("android.permission.ACCESS_COARSE_LOCATION", manifest_xml)
        self.assertIn("touch-action: manipulation", styles_css)

        # 7. WebAppView.js must be in sync with template.html, styles.css, and app.js
        self.assertIn("handleBackAction", webapp_view_js)
        self.assertNotIn("setupPullToRefresh", webapp_view_js)

    def test_06_eval_visited_map_drilldown_back_navigation_state_machine(self):
        """Eval: Simulates drilling down World -> US -> California and pressing Back step-by-step to Home."""
        app_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "app.js")
        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()

        # Remove trailing instantiation (`const app = new PlacesTrackerClient...`) so we can drive the state machine in a mock DOM
        cls_only = app_js.split("const app = new PlacesTrackerClient")[0]

        harness = (
            """
            const historyStack = ['#'];
            const elements = {};
            const makeEl = (id) => ({
              id,
              value: '',
              textContent: '',
              innerHTML: '',
              style: {},
              className: '',
              classList: {
                _set: new Set(id === 'nav-drawer' ? ['hidden'] : []),
                add(c) { this._set.add(c); },
                remove(c) { this._set.delete(c); },
                toggle(c, force) {
                  if (force === undefined) {
                    if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
                  } else if (force) {
                    this._set.add(c);
                  } else {
                    this._set.delete(c);
                  }
                },
                contains(c) { return this._set.has(c); }
              },
              addEventListener() {},
              getBoundingClientRect() { return { width: 800, height: 460 }; }
            });
            globalThis.window = {
              location: { hash: '', search: '', pathname: '/', reload() {} },
              history: {
                pushState(st, title, url) {
                  if (url && url.startsWith('#')) window.location.hash = url;
                  historyStack.push(window.location.hash);
                },
                replaceState() {}
              },
              addEventListener() {}
            };
            globalThis.document = {
              getElementById(id) {
                if (id === 'csv-import-modal') return null;
                if (!elements[id]) elements[id] = makeEl(id);
                return elements[id];
              },
              addEventListener() {}
            };
            globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            globalThis.sessionStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            try { Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true }); } catch (_) {}
            globalThis.requestAnimationFrame = (fn) => fn();
            globalThis.setTimeout = (fn) => { fn(); return 1; };
            globalThis.clearTimeout = () => {};
            """
            + cls_only
            + """
            (async () => {
              const client = new PlacesTrackerClient({});
              client.places = [
                { id: 'country:us', name: 'United States', category: 'country', country_code: 'US', status: 'visited' },
                { id: 'us_state:us-ca', name: 'California', category: 'us_state', country_code: 'US', state_code: 'US-CA', status: 'visited' },
                { id: 'np:yosemite', name: 'Yosemite National Park', category: 'national_park', country_code: 'US', state_code: 'US-CA', status: 'visited' }
              ];
              client.drawWorldMap = () => {};
              client.drawUSVectorMap = () => {};
              client.renderViewportPlacesList = () => {};
              client.renderUSParksList = () => {};

              // 1. Start on Home, then open Visited Map (World)
              client.openSection('home', 'city', true);
              client.openVisitedMapRoot();
              const step1 = { section: client.activeSection, mode: client.regionalMode, hash: window.location.hash };

              // 2. Long-press United States -> US States Map
              await client.drillDownCountry(client.places[0], { type: 'Feature', properties: { name: 'United States' } });
              const step2 = { section: client.activeSection, mode: client.regionalMode, hash: window.location.hash };

              // 3. Long-press California -> Single State Focus Map
              client.drillDownState(client.places[1], { type: 'Feature', properties: { name: 'California' } });
              const step3 = {
                section: client.activeSection,
                mode: client.regionalMode,
                state: client.focusedState && client.focusedState.place.state_code,
                hash: window.location.hash
              };

              // 4. Press Back #1 (from California) -> Must return to US States Map!
              const back1Handled = client.handleBackAction(true);
              const afterBack1 = {
                handled: back1Handled,
                section: client.activeSection,
                mode: client.regionalMode,
                focusedState: client.focusedState
              };

              // 5. Press Back #2 (from US States Map) -> Must return to World Visited Map!
              const back2Handled = client.handleBackAction(true);
              const afterBack2 = {
                handled: back2Handled,
                section: client.activeSection,
                mode: client.regionalMode,
                focusedCountry: client.focusedCountry
              };

              // 6. Press Back #3 (from World Visited Map) -> Must return to Home!
              const back3Handled = client.handleBackAction(true);
              const afterBack3 = {
                handled: back3Handled,
                section: client.activeSection
              };

              // 7. Press Back #4 (already at Home root) -> Returns false so Android can exit normally
              const back4Handled = client.handleBackAction(true);

              const out = JSON.stringify({
                step1,
                step2,
                step3,
                afterBack1,
                afterBack2,
                afterBack3,
                back4Handled
              });
              if (typeof console !== 'undefined' && console.log) console.log(out);
              else if (typeof print !== 'undefined') print(out);
            })().catch(e => {
              const errOut = JSON.stringify({ error: String(e), stack: e && e.stack });
              if (typeof console !== 'undefined' && console.log) console.log(errOut);
              else if (typeof print !== 'undefined') print(errOut);
            });
            """
        )

        res = run_js_eval(harness)
        self.assertEqual(res["step1"], {"section": "visited_map", "mode": "world", "hash": "#visited_map"})
        self.assertEqual(res["step2"], {"section": "visited_map", "mode": "us_states", "hash": "#visited_map/country/US"})
        self.assertEqual(
            res["step3"],
            {"section": "visited_map", "mode": "state_focus", "state": "US-CA", "hash": "#visited_map/state/US-CA"},
        )
        self.assertEqual(
            res["afterBack1"],
            {"handled": True, "section": "visited_map", "mode": "us_states", "focusedState": None},
        )
        self.assertEqual(
            res["afterBack2"],
            {"handled": True, "section": "visited_map", "mode": "world", "focusedCountry": None},
        )
        self.assertEqual(
            res["afterBack3"],
            {"handled": True, "section": "home"},
        )
        self.assertFalse(res["back4Handled"])

    def test_07_eval_benchmark_50_tricky_places_been_rows_zero_unresolved(self):
        """Eval: Benchmarks 30+ tricky Places Been rows (airports, UNESCO, split landmarks, Indian/SE Asian cities) for 100% resolution."""
        harness = (
            self.js_bundle
            + """
        (async () => {
          let state = { places: {}, custom_catalog: [], activity_log: [] };
          const mockRepo = {
            loadUserState: async () => state,
            saveUserState: async (nextState) => { state = nextState; }
          };
          const svc = new CatalogService(mockRepo);

          const trickyCsv = [
            'lat;lon;country;city;been',
            '47.9063;-122.2816;"us";"Snohomish County (Paine Field)";"been"',
            '33.3078;-111.6550;"us";"Phoenix-Mesa Gateway";"been"',
            '35.3878;-80.7091;"us";"Concord-Padgett Regional";"been"',
            '38.5089;-122.8128;"us";"Charles M. Schulz - Sonoma County";"been"',
            '37.8199;-122.4783;"us";"Golden Gate Bridge";"been"',
            '37.8021;-122.4187;"us";"Lombard Street";"been"',
            '51.5055;-0.0754;"gb";"Tower Bridge";"been"',
            '51.5007;-0.1246;"gb";"Palace of Westminster & Big Ben";"been"',
            '12.6165;80.1927;"in";"Mahabalipuram";"been"',
            '9.9195;78.1193;"in";"Meenakshi Amman Temple";"been"',
            '13.0339;80.2699;"in";"Kapaleeshwarar Temple";"been"',
            '15.3350;76.4600;"in";"Hampi (Group of Monuments at Hampi)";"been"',
            '18.6298;73.7997;"in";"Pimpri";"been"',
            '12.8342;79.7036;"in";"Kanchipuram";"been"',
            '13.1623;75.9951;"in";"Sacred Ensembles of the Hoysalas";"been"',
            '15.9486;75.8164;"in";"Pattadakal";"been"',
            '21.1717;94.8585;"mm";"Bagan";"want"',
            '-7.7520;110.4914;"id";"Prambanan Temple Compounds";"want"',
            '14.3532;100.5684;"th";"Ayutthaya (Historic City of Ayutthaya)";"want"',
            '17.0194;99.7039;"th";"Sukhothai";"want"',
            '7.9570;80.7603;"lk";"Sigiriya";"want"',
            '6.0267;80.2175;"lk";"Galle";"want"'
          ].join('\\n');

          const res = await svc.importCsv(trickyCsv, 'append');
          const out = JSON.stringify(res);
          if (typeof console !== 'undefined' && console.log) console.log(out);
          else if (typeof print !== 'undefined') print(out);
        })().catch(e => {
          const errOut = JSON.stringify({ error: String(e), stack: e && e.stack });
          if (typeof console !== 'undefined' && console.log) console.log(errOut);
          else if (typeof print !== 'undefined') print(errOut);
        });
        """
        )
        res = run_js_eval(harness)
        self.assertEqual(res["unresolved"], [], f"Unresolved rows found: {res['unresolved']}")
        self.assertEqual(res["visited_count"], 16)
        self.assertEqual(res["bucket_count"], 6)

    def test_08_eval_statistics_and_recommendations_computation(self):
        """Eval: Verifies CatalogService.getStats and recommendPlaces accurately compute category totals and recommendations."""
        harness = (
            self.js_bundle
            + """
        (async () => {
          let state = { places: {}, custom_catalog: [], activity_log: [] };
          const mockRepo = {
            loadUserState: async () => state,
            saveUserState: async (nextState) => { state = nextState; }
          };
          const svc = new CatalogService(mockRepo);
          await svc.markPlaces({
            places: ['Seattle', 'San Francisco', 'Yosemite National Park', 'Golden Gate Bridge', 'airport:sea'],
            status: 'visited'
          });
          await svc.markPlaces({
            places: ['Tokyo', 'Mount Fuji'],
            status: 'bucket_list'
          });

          const catalog = svc.getMergedCatalog(state);
          const stats = svc.computeStats(catalog);
          const recs = svc.recommendPlaces(catalog, 'California');

          const out = JSON.stringify({
            stats,
            recsCount: recs.unvisited_recommendations ? recs.unvisited_recommendations.length : 0,
            alreadyVisIds: (recs.already_visited || []).map(r => r.id)
          });
          if (typeof console !== 'undefined' && console.log) console.log(out);
          else if (typeof print !== 'undefined') print(out);
        })().catch(e => {
          const errOut = JSON.stringify({ error: String(e), stack: e && e.stack });
          if (typeof console !== 'undefined' && console.log) console.log(errOut);
          else if (typeof print !== 'undefined') print(errOut);
        });
        """
        )
        res = run_js_eval(harness)
        cats = res["stats"]["summary"]
        self.assertEqual(cats["country"]["visited"], 1)  # US visited
        self.assertEqual(cats["country"]["bucket_list"], 1)  # JP bucket_list
        self.assertEqual(cats["us_state"]["visited"], 2)  # WA + CA visited
        self.assertEqual(cats["city"]["visited"], 2)  # Seattle + SF
        self.assertEqual(cats["national_park"]["visited"], 1)  # Yosemite
        self.assertEqual(cats["airport"]["visited"], 1)  # SEA
        self.assertGreater(res["recsCount"], 0)
        self.assertIn("np:yosemite", res["alreadyVisIds"])

    def test_09_eval_drawer_and_long_press_touch_debounce_regressions(self):
        """Eval: Verifies hamburger drawer Back priority and 650ms post-long-press click suppression."""
        app_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "app.js")
        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()

        cls_only = app_js.split("const app = new PlacesTrackerClient")[0]

        harness = (
            """
            const elements = {};
            const makeEl = (id) => ({
              id,
              value: '',
              textContent: '',
              innerHTML: '',
              style: {},
              className: '',
              classList: {
                _set: new Set(id === 'nav-drawer' ? ['hidden'] : []),
                add(c) { this._set.add(c); },
                remove(c) { this._set.delete(c); },
                toggle(c, force) {
                  if (force === undefined) {
                    if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
                  } else if (force) {
                    this._set.add(c);
                  } else {
                    this._set.delete(c);
                  }
                },
                contains(c) { return this._set.has(c); }
              },
              addEventListener() {},
              getBoundingClientRect() { return { width: 800, height: 460 }; }
            });
            globalThis.window = {
              location: { hash: '', search: '', pathname: '/', reload() {} },
              history: { pushState() {}, replaceState() {} },
              addEventListener() {}
            };
            globalThis.document = {
              getElementById(id) {
                if (id === 'csv-import-modal') return null;
                if (!elements[id]) elements[id] = makeEl(id);
                return elements[id];
              },
              addEventListener() {}
            };
            globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            globalThis.sessionStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            try { Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true }); } catch (_) {}
            globalThis.requestAnimationFrame = (fn) => fn();
            globalThis.setTimeout = (fn) => { fn(); return 1; };
            globalThis.clearTimeout = () => {};
            """
            + cls_only
            + """
            (() => {
              const client = new PlacesTrackerClient({});
              client.drawWorldMap = () => {};
              client.drawUSVectorMap = () => {};
              client.renderViewportPlacesList = () => {};
              client.renderUSParksList = () => {};

              // Open Visited Map, then open Hamburger Drawer
              client.openVisitedMapRoot();
              client.toggleNavDrawer(true);
              const drawerOpenBefore = !document.getElementById('nav-drawer').classList.contains('hidden');

              // Pressing Back while drawer is open must ONLY close drawer and keep section === 'visited_map'
              const backHandled = client.handleBackAction(true);
              const drawerOpenAfter = !document.getElementById('nav-drawer').classList.contains('hidden');
              const sectionAfterDrawerClose = client.activeSection;

              // Clicking Settings button once opens 'settings'; clicking Settings button again closes it back to 'visited_map'
              client.toggleSettingsDrawer();
              const sectionAfterSettingsClick1 = client.activeSection;
              client.toggleSettingsDrawer();
              const sectionAfterSettingsClick2 = client.activeSection;

              const out = JSON.stringify({
                drawerOpenBefore,
                backHandled,
                drawerOpenAfter,
                sectionAfterDrawerClose,
                sectionAfterSettingsClick1,
                sectionAfterSettingsClick2
              });
              if (typeof console !== 'undefined' && console.log) console.log(out);
              else if (typeof print !== 'undefined') print(out);
            })();
            """
        )
        res = run_js_eval(harness)
        self.assertTrue(res["drawerOpenBefore"])
        self.assertTrue(res["backHandled"])
        self.assertFalse(res["drawerOpenAfter"])
        self.assertEqual(res["sectionAfterDrawerClose"], "visited_map")
        self.assertEqual(res["sectionAfterSettingsClick1"], "settings")
        self.assertEqual(res["sectionAfterSettingsClick2"], "visited_map")
        self.assertIn("now - this.lastLongPressAt < 650", app_js)
        self.assertIn("this.suppressClickUntil = now + 550", app_js)
        self.assertIn("Date.now() < this.suppressClickUntil", app_js)

    def test_10_eval_90_day_google_login_persistence(self):
        """Eval: Verifies 10-year (until explicit Sign Out) login session persistence across Web, Worker HMAC-SHA256, and Android."""
        app_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "app.js")
        router_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "controllers", "HttpRouter.js")
        main_activity_path = os.path.join(
            ROOT_DIR, "android", "app", "src", "main", "java", "com", "placestracker", "app", "MainActivity.kt"
        )

        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()
        with open(router_js_path, "r", encoding="utf-8") as f:
            router_js = f.read()
        with open(main_activity_path, "r", encoding="utf-8") as f:
            main_activity_kt = f.read()

        # 1. Backend Cloudflare Worker must mint and verify 10-year HMAC-SHA256 session tokens + JWKS
        self.assertIn("SESSION_MAX_AGE_MS = 3650 * 24 * 60 * 60 * 1000", router_js)
        self.assertIn("mintWorkerSessionToken", router_js)
        self.assertIn("verifyWorkerSessionToken", router_js)
        self.assertIn("verifyGoogleJwtWithJwks", router_js)

        # 2. Android MainActivity must persist saved_google_id_token & use silentSignIn + getSavedAuth + saveSessionToken
        self.assertIn("saved_google_id_token", main_activity_kt)
        self.assertIn("fun getSavedAuth(): String", main_activity_kt)
        self.assertIn("fun saveSessionToken(", main_activity_kt)
        self.assertIn("silentSignIn()", main_activity_kt)
        self.assertIn("window.PlacesAndroidAuth.getSavedAuth", app_js)
        self.assertIn("window.PlacesAndroidAuth.saveSessionToken", app_js)

        # 3. Runtime JS eval: token issued 2 years (730 days) ago must STILL be valid (< 10y),
        #    while token issued 11 years (4015 days) ago must be rejected (> 10y).
        cls_only = app_js.split("const app = new PlacesTrackerClient")[0]
        harness = (
            """
            const elements = {};
            const makeEl = (id) => ({
              id, value: '', textContent: '', innerHTML: '', style: {}, className: '',
              classList: { _set: new Set(), add(){}, remove(){}, toggle(){}, contains(){ return false; } },
              addEventListener() {},
              getBoundingClientRect() { return { width: 800, height: 460 }; }
            });
            globalThis.window = {
              location: { hash: '', search: '', pathname: '/', reload() {} },
              history: { pushState() {}, replaceState() {} },
              addEventListener() {}
            };
            globalThis.document = {
              getElementById(id) { if (!elements[id]) elements[id] = makeEl(id); return elements[id]; },
              addEventListener() {}
            };
            globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            globalThis.sessionStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            try { Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true }); } catch (_) {}
            globalThis.requestAnimationFrame = () => {};
            globalThis.setTimeout = () => 1;
            globalThis.clearTimeout = () => {};
            if (typeof globalThis.atob === 'undefined') {
              globalThis.atob = (b64) => Buffer.from(b64, 'base64').toString('binary');
            }
            if (typeof globalThis.btoa === 'undefined') {
              globalThis.btoa = (bin) => Buffer.from(bin, 'binary').toString('base64');
            }
            """
            + cls_only
            + """
            (() => {
              const client = Object.create(PlacesTrackerClient.prototype);
              const makeJwt = (iatSec) => {
                const hdr = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }));
                const body = btoa(JSON.stringify({
                  iss: 'worker-session',
                  email: 'madhavsankar@gmail.com',
                  iat: iatSec,
                  exp: iatSec + 3650 * 86400
                }));
                return hdr + '.' + body + '.sig';
              };
              const nowSec = Math.floor(Date.now() / 1000);
              const token2YearsOld = makeJwt(nowSec - 730 * 24 * 3600);
              const token11YearsOld = makeJwt(nowSec - 4015 * 24 * 3600);

              const out = JSON.stringify({
                valid2Years: client.isGoogleTokenValid(token2YearsOld),
                valid11Years: client.isGoogleTokenValid(token11YearsOld)
              });
              if (typeof console !== 'undefined' && console.log) console.log(out);
              else if (typeof print !== 'undefined') print(out);
            })();
            """
        )
        res = run_js_eval(harness)
        self.assertTrue(res["valid2Years"], "Token issued 2 years ago must remain valid for 10-year session persistence")
        self.assertFalse(res["valid11Years"], "Token issued 11 years ago must expire after 10 years")

    def test_11_eval_qa_subagent_audit_fixes(self):
        """Eval: Guards all 5 QA Subagent audit fixes across Home, Visited Map, My Places, Statistics, Gemini AI Logger, and Android Back navigation."""
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        template_path = os.path.join(root_dir, "cloudflare", "src", "ui", "template.html")
        app_js_path = os.path.join(root_dir, "cloudflare", "src", "ui", "app.js")
        gemini_js_path = os.path.join(root_dir, "cloudflare", "src", "services", "GeminiAgentService.js")
        catalog_js_path = os.path.join(root_dir, "cloudflare", "src", "services", "CatalogService.js")
        main_activity_path = os.path.join(
            root_dir, "android", "app", "src", "main", "java", "com", "placestracker", "app", "MainActivity.kt"
        )

        with open(template_path, "r", encoding="utf-8") as f:
            template_html = f.read()
        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()
        with open(gemini_js_path, "r", encoding="utf-8") as f:
            gemini_js = f.read()
        with open(catalog_js_path, "r", encoding="utf-8") as f:
            catalog_js = f.read()
        with open(main_activity_path, "r", encoding="utf-8") as f:
            main_activity_kt = f.read()

        # 1. Home Status Filter options & Map Projection Selector wiring
        self.assertIn('<option value="unvisited" selected>Unvisited Only</option>', template_html)
        self.assertIn('<option value="visited">Visited Only</option>', template_html)
        self.assertIn('<option value="bucket_list">Want to Go</option>', template_html)
        self.assertIn('<option value="all">All Places</option>', template_html)
        self.assertIn('onclick="app.toggleSettingsDrawer(false)"', template_html)
        self.assertIn('id="map-proj-select" onchange="app.drawUSVectorMap(true)"', template_html)

        # 2. Interactive status badges in My Places & Statistics, NFD capital matching, and 0/0 donut guard
        self.assertIn("app.cyclePlaceStatus(", app_js)
        self.assertIn(".normalize('NFD')", app_js)
        self.assertIn(".replace(/[\\u0300-\\u036f]/g, '')", app_js)
        self.assertIn("const pct = tot > 0 ? Math.min(100, Math.round((vis / tot) * 100)) : 0;", app_js)
        self.assertIn("this.userSelectedStatsCircle", app_js)

        # 3. Gemini fallback word-boundary matching & custom place continent resolution
        self.assertIn('new RegExp(`\\\\b${escaped}\\\\b`, "i")', gemini_js)
        self.assertIn('(countryEntry && countryEntry.continent) || "North America"', catalog_js)

        # 4. Android MainActivity Back navigation exits cleanly when already at Home root
        self.assertIn("isEnabled = false", main_activity_kt)
        self.assertIn("onBackPressedDispatcher.onBackPressed()", main_activity_kt)

    def test_12_eval_mcp_tools_annotations_license_and_execution(self):
        """Eval: Verifies LICENSE file, M8ven badge, all 4 boolean hints on every MCP tool, and end-to-end execution of all 7 MCP tools."""
        import tempfile
        from mcp_server import McpJsonRpcProcessor
        from db import PlacesDB

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        license_path = os.path.join(root_dir, "LICENSE")
        readme_path = os.path.join(root_dir, "README.md")
        self.assertTrue(os.path.exists(license_path), "LICENSE file must exist at repository root")
        with open(license_path, "r", encoding="utf-8") as f:
            self.assertIn("MIT License", f.read())
        with open(readme_path, "r", encoding="utf-8") as f:
            self.assertIn("https://m8ven.ai/badge/mcp/madhavsankar-placestracker-udg977", f.read())

        required_hints = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
        with tempfile.TemporaryDirectory() as tmpdir:
            db = PlacesDB(os.path.join(tmpdir, "mcp_test.db"))
            proc = McpJsonRpcProcessor(db)

            tools_resp = proc.process_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            tools = tools_resp["result"]["tools"]
            self.assertEqual(len(tools), 7)
            for tool in tools:
                ann = tool.get("annotations", {})
                for hint in required_hints:
                    self.assertIn(hint, ann, f"Tool {tool['name']} missing {hint}")
                    self.assertIsInstance(ann[hint], bool, f"Tool {tool['name']} hint {hint} must be boolean")

            # Exercise all 7 declared MCP tools end-to-end
            dashboard_out = os.path.join(tmpdir, "dash.html")
            tool_calls = [
                ("places_mark", {"places": ["Kyoto", "Zion National Park"], "status": "visited"}),
                ("places_stats", {}),
                ("places_search", {"query": "Kyoto", "status": "visited"}),
                ("places_recommend", {"destination": "Japan"}),
                ("places_add_custom", {"name": "Hidden Falls", "category": "national_park", "country_code": "US", "state_code": "WA"}),
                ("places_render_dashboard", {"output_path": dashboard_out}),
                ("places_csv", {"action": "export"}),
            ]
            for idx, (tool_name, args) in enumerate(tool_calls, start=2):
                resp = proc.process_message({
                    "jsonrpc": "2.0",
                    "id": idx,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                })
                self.assertFalse(resp["result"]["isError"], f"MCP tool {tool_name} failed: {resp}")
                payload = json.loads(resp["result"]["content"][0]["text"])
                self.assertIsInstance(payload, dict)
            self.assertTrue(os.path.exists(dashboard_out))

    def test_13_eval_zero_catalog_and_extended_city_duplicates_and_variant_status_migration(self):
        """Eval: Verifies zero 'City' vs 'City, ST' duplicates across catalog + extended cities, and preserves visited/want status across variants."""
        # 1. Static catalog must have zero duplicate (country, state, base_name) cities and consistent 'City, ST' US city names
        cities_path = os.path.join(ROOT_DIR, "data", "catalog", "cities.json")
        aliases_path = os.path.join(ROOT_DIR, "data", "catalog", "aliases.json")
        app_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "app.js")
        with open(cities_path, "r", encoding="utf-8") as f:
            cities = json.load(f)
        with open(aliases_path, "r", encoding="utf-8") as f:
            aliases = json.load(f)
        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()

        import unicodedata

        seen_city_keys = {}
        for c in cities:
            cc = c.get("country_code", "").upper()
            sc = c.get("state_code", "").upper()
            nm = c["name"].strip()
            if cc == "US" and len(sc) == 2 and nm != "Washington, D.C.":
                self.assertRegex(nm, r",\s*[A-Z]{2}$", f"US city '{nm}' ({c['id']}) must end with ', ST'")
            deacc = "".join(ch for ch in unicodedata.normalize("NFD", nm) if unicodedata.category(ch) != "Mn").lower()
            base = re.sub(r"\s*\([^)]*\)", "", deacc)
            base = re.sub(r",\s*[a-z]{2,3}$", "", base).strip()
            base = re.sub(r"[^a-z0-9]+", " ", base).strip()
            key = (cc, sc, base)
            if key in seen_city_keys:
                prev_c = seen_city_keys[key]
                if sc:
                    self.fail(f"Duplicate static city for {key}: {c['id']} ('{nm}') vs {prev_c['id']} ('{prev_c['name']}')")
                d_sq = (c.get("lat", 0) - prev_c.get("lat", 0)) ** 2 + (c.get("lng", 0) - prev_c.get("lng", 0)) ** 2
                self.assertGreaterEqual(
                    d_sq,
                    0.14,
                    f"Duplicate nearby static city for {key}: {c['id']} ('{nm}') vs {prev_c['id']} ('{prev_c['name']}')",
                )
            seen_city_keys[key] = c

        # 2. Runtime CatalogService.getMergedCatalog must collapse 'Buford' (city:sm_1840013678) into 'Buford, GA' (city:buford)
        #    and strictly preserve visited > bucket_list > unvisited across variants!
        cls_only = app_js.split("const app = new PlacesTrackerClient")[0]
        harness = (
            """
            const elements = {};
            const makeEl = (id) => ({
              id, value: '', textContent: '', innerHTML: '', style: {}, className: '',
              classList: { _set: new Set(), add(){}, remove(){}, toggle(){}, contains(){ return false; } },
              addEventListener() {},
              getBoundingClientRect() { return { width: 800, height: 460 }; }
            });
            globalThis.window = {
              __PLACE_ALIASES__: """
            + json.dumps(aliases)
            + """,
              location: { hash: '', search: '', pathname: '/', reload() {} },
              history: { pushState() {}, replaceState() {} },
              addEventListener() {}
            };
            globalThis.document = {
              getElementById(id) { if (!elements[id]) elements[id] = makeEl(id); return elements[id]; },
              addEventListener() {}
            };
            globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            globalThis.sessionStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            try { Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true }); } catch (_) {}
            globalThis.requestAnimationFrame = () => {};
            globalThis.setTimeout = () => 1;
            globalThis.clearTimeout = () => {};
            """
            + self.js_bundle
            + "\n"
            + cls_only
            + """
            (() => {
              let state = {
                places: {
                  'city:sm_1840013678': { status: 'visited', is_favorite: true },
                  'city:buford': { status: 'bucket_list', is_favorite: false },
                  'city:sm_1840014745': { status: 'bucket_list', is_favorite: false }
                },
                custom_catalog: [
                  { id: 'city:sm_1840013678', name: 'Buford', category: 'city', country_code: 'US', state_code: 'GA', lat: 34.12, lng: -83.99 },
                  { id: 'city:sm_1840014745', name: 'Lawrenceville', category: 'city', country_code: 'US', state_code: 'GA', lat: 33.95, lng: -83.99 }
                ],
                activity_log: []
              };
              const svc = new CatalogService({
                loadUserState: async () => state,
                saveUserState: async (next) => { state = next; }
              });
              const merged = svc.getMergedCatalog(state);
              const bufordMatches = merged.filter(p => p.category === 'city' && p.name.toLowerCase().includes('buford'));

              // Also test frontend mergeExtendedCitiesIntoPlaces with worldcities_compact rows
              const client = Object.create(PlacesTrackerClient.prototype);
              client.places = merged.map(p => ({ ...p }));
              client.mergeExtendedCitiesIntoPlaces(
                [
                  [1840013678, 'Buford', 'US', 'GA', 34.12, -83.99, 17997],
                  [1840099999, 'Testville Oaks', 'US', 'GA', 34.99, -83.55, 2500]
                ],
                { 'city:sm_1840013678': 'visited' },
                {}
              );
              const clientBuford = client.places.filter(p => p.category === 'city' && p.name.toLowerCase().includes('buford'));
              const newTown = client.places.find(p => p.id === 'city:sm_1840099999');
              const lawrenceville = client.places.find(p => p.id === 'city:lawrenceville');

              const out = JSON.stringify({
                serverBufordCount: bufordMatches.length,
                serverBufordName: bufordMatches[0] && bufordMatches[0].name,
                serverBufordStatus: bufordMatches[0] && bufordMatches[0].status,
                serverBufordFav: bufordMatches[0] && bufordMatches[0].is_favorite,
                clientBufordCount: clientBuford.length,
                lawrencevilleStatus: lawrenceville && lawrenceville.status,
                newTownName: newTown && newTown.name
              });
              if (typeof console !== 'undefined' && console.log) console.log(out);
              else if (typeof print !== 'undefined') print(out);
            })();
            """
        )
        res = run_js_eval(harness)
        self.assertEqual(res["serverBufordCount"], 1, "Must return exactly 1 Buford entry (no Buford + Buford, GA duplicate)")
        self.assertEqual(res["serverBufordName"], "Buford, GA")
        self.assertEqual(res["serverBufordStatus"], "visited", "Visited status from variant must win over bucket_list/unvisited")
        self.assertEqual(res["serverBufordFav"], 1)
        self.assertEqual(res["clientBufordCount"], 1, "mergeExtendedCitiesIntoPlaces must not create duplicate Buford")
        self.assertEqual(res["lawrencevilleStatus"], "bucket_list", "Want-to-go status from variant must transfer to canonical entry")
        self.assertEqual(res["newTownName"], "Testville Oaks, GA", "New extended US towns must format as 'Town, ST'")

    def test_14_eval_us_electoral_votes_and_india_lok_sabha_stats(self):
        """Eval: Verifies US 538 Electoral Votes and India 543 Lok Sabha seats totals and Statistics page percentages."""
        us_path = os.path.join(ROOT_DIR, "data", "catalog", "us_states.json")
        in_path = os.path.join(ROOT_DIR, "data", "catalog", "indian_states.json")
        app_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "app.js")
        with open(us_path, "r", encoding="utf-8") as f:
            us_states = json.load(f)
        with open(in_path, "r", encoding="utf-8") as f:
            in_states = json.load(f)
        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()

        self.assertEqual(len(us_states), 51)
        self.assertEqual(sum(s.get("electoral_votes", 0) for s in us_states), 538)
        self.assertTrue(all(s.get("electoral_votes", 0) >= 3 for s in us_states))

        self.assertEqual(len(in_states), 36)
        self.assertEqual(sum(s.get("lok_sabha_seats", 0) for s in in_states), 543)
        self.assertTrue(all(s.get("lok_sabha_seats", 0) >= 1 for s in in_states))

        cls_only = app_js.split("const app = new PlacesTrackerClient")[0]
        harness = (
            """
            const elements = {};
            const makeEl = (id) => ({
              id, value: '', textContent: '', innerHTML: '', style: {}, className: '',
              classList: { _set: new Set(), add(){}, remove(){}, toggle(){}, contains(){ return false; } },
              addEventListener() {},
              getBoundingClientRect() { return { width: 800, height: 460 }; }
            });
            globalThis.window = {
              location: { hash: '', search: '', pathname: '/', reload() {} },
              history: { pushState() {}, replaceState() {} },
              addEventListener() {}
            };
            globalThis.document = {
              getElementById(id) { if (!elements[id]) elements[id] = makeEl(id); return elements[id]; },
              addEventListener() {}
            };
            globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            globalThis.sessionStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            try { Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true }); } catch (_) {}
            globalThis.requestAnimationFrame = () => {};
            globalThis.setTimeout = () => 1;
            globalThis.clearTimeout = () => {};
            """
            + self.js_bundle
            + "\n"
            + cls_only
            + """
            (() => {
              const state = {
                places: {
                  'city:san_francisco': { status: 'visited' },
                  'city:buford': { status: 'visited' },
                  'city:mumbai': { status: 'visited' },
                  'city:chennai': { status: 'visited' }
                },
                custom_catalog: [],
                activity_log: []
              };
              const svc = new CatalogService({
                loadUserState: async () => state,
                saveUserState: async () => {}
              });
              const merged = svc.getMergedCatalog(state);
              const stats = svc.computeStats(merged);

              const client = Object.create(PlacesTrackerClient.prototype);
              client.places = merged;
              client.visitedColor = '#10b981';
              client.activeStatsCircle = null;
              client.renderStatisticsPage();
              const belowMajorityHtml = elements['stats-donuts-grid'].innerHTML;

              // Now mark enough US & Indian states to cross >50% (270+ EV and 272+ Lok Sabha seats)
              const majorityState = {
                places: {
                  'city:san_francisco': { status: 'visited' }, // CA 54
                  'city:austin': { status: 'visited' },        // TX 40
                  'city:miami': { status: 'visited' },         // FL 30
                  'city:new_york': { status: 'visited' },      // NY 28
                  'city:philadelphia': { status: 'visited' },  // PA 19
                  'city:chicago': { status: 'visited' },       // IL 19
                  'city:columbus': { status: 'visited' },      // OH 17
                  'city:buford': { status: 'visited' },        // GA 16
                  'city:charlotte': { status: 'visited' },     // NC 16
                  'city:detroit': { status: 'visited' },       // MI 15
                  'city:boston': { status: 'visited' },        // MA 11
                  'city:phoenix': { status: 'visited' },       // AZ 11
                  'city:seattle': { status: 'visited' },       // WA 12 -> total > 270/538 (>50%)
                  'city:lucknow': { status: 'visited' },       // UP 80
                  'city:mumbai': { status: 'visited' },        // MH 48
                  'city:kolkata': { status: 'visited' },       // WB 42
                  'city:patna': { status: 'visited' },         // BR 40
                  'city:chennai': { status: 'visited' },       // TN 39
                  'city:bhopal': { status: 'visited' }         // MP 29 -> total 278/543 (>50%)
                },
                custom_catalog: [],
                activity_log: []
              };
              const mergedMaj = svc.getMergedCatalog(majorityState);
              const statsMaj = svc.computeStats(mergedMaj);
              client.places = mergedMaj;
              client.renderStatisticsPage();
              const aboveMajorityHtml = elements['stats-donuts-grid'].innerHTML;

              const out = JSON.stringify({
                usEv: stats.summary.us_electoral_votes,
                inLs: stats.summary.india_lok_sabha_seats,
                donutsHtml: belowMajorityHtml,
                usEvMaj: statsMaj.summary.us_electoral_votes,
                inLsMaj: statsMaj.summary.india_lok_sabha_seats,
                aboveMajorityHtml
              });
              if (typeof console !== 'undefined' && console.log) console.log(out);
              else if (typeof print !== 'undefined') print(out);
            })();
            """
        )
        res = run_js_eval(harness)
        # CA (54) + GA (16) = 70 / 538 = 13.0% (separate US Electoral Votes circle below US States)
        self.assertEqual(res["usEv"]["visited"], 70)
        self.assertEqual(res["usEv"]["total"], 538)
        self.assertEqual(res["usEv"]["percent"], 13.0)
        self.assertFalse(res["usEv"]["majority_completed"])
        self.assertIn("selectStatsCircle('us_electoral')", res["donutsHtml"])
        self.assertIn("US Electoral Votes", res["donutsHtml"])
        self.assertIn("70/538", res["donutsHtml"])
        self.assertIn("13.0%", res["donutsHtml"])
        self.assertLess(
            res["donutsHtml"].index("selectStatsCircle('us_states')"),
            res["donutsHtml"].index("selectStatsCircle('us_electoral')"),
        )
        self.assertNotIn("Majority Completed", res["donutsHtml"])

        # MH (48) + TN (39) = 87 / 543 = 16.0% (separate India Lok Sabha circle below Indian States)
        self.assertEqual(res["inLs"]["visited"], 87)
        self.assertEqual(res["inLs"]["total"], 543)
        self.assertEqual(res["inLs"]["percent"], 16.0)
        self.assertFalse(res["inLs"]["majority_completed"])
        self.assertIn("selectStatsCircle('india_lok_sabha')", res["donutsHtml"])
        self.assertIn("India Lok Sabha", res["donutsHtml"])
        self.assertIn("87/543", res["donutsHtml"])
        self.assertIn("16.0%", res["donutsHtml"])
        self.assertLess(
            res["donutsHtml"].index("selectStatsCircle('indian_states')"),
            res["donutsHtml"].index("selectStatsCircle('india_lok_sabha')"),
        )

        # Above 50% (>269 EV and >271 Lok Sabha seats) must show Majority Completed badge!
        self.assertTrue(res["usEvMaj"]["majority_completed"])
        self.assertTrue(res["inLsMaj"]["majority_completed"])
        self.assertEqual(res["aboveMajorityHtml"].count("Majority Completed"), 2)

        # Order on Statistics page: Travel Statistics (#stats-donuts-grid) -> Geographical Statistics (#stats-geo-extremes) -> Country/Circle List (#stats-circle-detail)
        template_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "template.html")
        with open(template_path, "r", encoding="utf-8") as f:
            tpl = f.read()
        self.assertLess(tpl.index('id="stats-donuts-grid"'), tpl.index('id="stats-geo-extremes"'))
        self.assertLess(tpl.index('id="stats-geo-extremes"'), tpl.index('id="stats-circle-detail"'))

    def test_12_eval_storage_repository_service_account_iam_auth(self):
        """Eval: Verifies StorageRepository parses both raw and base64 Service Account JSON and attaches IAM auth headers."""
        import base64
        import json

        storage_repo_path = os.path.join(ROOT_DIR, "cloudflare", "src", "repositories", "StorageRepository.js")
        with open(storage_repo_path, "r", encoding="utf-8") as f:
            storage_src = (
                f.read()
                .replace(
                    'import { DEFAULT_FIREBASE_PROJECT_ID, KV_KEY } from "../config/constants.js";',
                    'const DEFAULT_FIREBASE_PROJECT_ID = ""; const KV_KEY = "places_state";',
                )
                .replace("export class StorageRepository", "class StorageRepository")
            )

        sample_sa = json.dumps({
            "type": "service_account",
            "project_id": "places-demo",
            "client_email": "worker@places-demo.iam.gserviceaccount.com",
            "private_key": "-----BEGIN PRIVATE KEY-----\\nMIIB\\n-----END PRIVATE KEY-----\\n",
        })
        sample_sa_b64 = base64.b64encode(sample_sa.encode("utf-8")).decode("ascii")

        harness = (
            """
            if (typeof atob === 'undefined') {
              globalThis.atob = (b64) => {
                const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
                let str = String(b64).replace(/=+$/, '');
                let output = '';
                for (let bc = 0, bs = 0, buffer, idx = 0; (buffer = str.charAt(idx++)); ~buffer && ((bs = bc % 4 ? bs * 64 + buffer : buffer), bc++ % 4) ? (output += String.fromCharCode(255 & (bs >> ((-2 * bc) & 6)))) : 0) {
                  buffer = chars.indexOf(buffer);
                }
                return output;
              };
            }
            """
            + storage_src
            + f"""
            const rawSa = StorageRepository.parseServiceAccountJson({sample_sa!r});
            const b64Sa = StorageRepository.parseServiceAccountJson({sample_sa_b64!r});
            const repo = new StorageRepository({{ FIREBASE_SERVICE_ACCOUNT_JSON: {sample_sa_b64!r} }}, 'alice@gmail.com');
            const out = JSON.stringify({{
              rawEmail: rawSa && rawSa.client_email,
              b64Email: b64Sa && b64Sa.client_email,
              projectId: repo.firebaseProjectId,
              userId: repo.userId
            }});
            if (typeof console !== 'undefined' && console.log) console.log(out);
            else if (typeof print !== 'undefined') print(out);
            """
        )
        res = run_js_eval(harness)
        self.assertEqual(res["rawEmail"], "worker@places-demo.iam.gserviceaccount.com")
        self.assertEqual(res["b64Email"], "worker@places-demo.iam.gserviceaccount.com")
        self.assertEqual(res["projectId"], "places-demo")
        self.assertEqual(res["userId"], "alice")

    def test_15_eval_stats_default_none_selected_and_wanderlog_clean_handling(self):
        """Eval: Verifies Statistics page defaults to nothing selected and Wanderlog links parse readable trips or fail cleanly without guessing."""
        template_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "template.html")
        app_js_path = os.path.join(ROOT_DIR, "cloudflare", "src", "ui", "app.js")
        with open(template_path, "r", encoding="utf-8") as f:
            tpl = f.read()
        with open(app_js_path, "r", encoding="utf-8") as f:
            app_js = f.read()

        self.assertIn('id="wanderlog-helper-details"', tpl)
        self.assertIn("app.copyWanderlogPrompt()", tpl)
        self.assertIn("this.activeStatsCircle = null;", app_js)

        cls_only = app_js.split("const app = new PlacesTrackerClient")[0]
        harness = (
            """
            const elements = {};
            const makeEl = (id) => ({
              id, value: '', textContent: '', innerHTML: '', style: {}, className: '', open: false,
              classList: {
                _set: new Set(['hidden']),
                add(c){ this._set.add(c); },
                remove(c){ this._set.delete(c); },
                toggle(c){ if (this._set.has(c)) this._set.delete(c); else this._set.add(c); },
                contains(c){ return this._set.has(c); }
              },
              addEventListener() {},
              getBoundingClientRect() { return { width: 800, height: 460 }; }
            });
            globalThis.window = {
              location: { hash: '', search: '', pathname: '/', reload() {} },
              history: { pushState() {}, replaceState() {} },
              addEventListener() {}
            };
            globalThis.document = {
              getElementById(id) { if (!elements[id]) elements[id] = makeEl(id); return elements[id]; },
              addEventListener() {}
            };
            globalThis.localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            globalThis.sessionStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
            try { Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true }); } catch (_) {}
            globalThis.requestAnimationFrame = () => {};
            globalThis.setTimeout = () => 1;
            globalThis.clearTimeout = () => {};

            globalThis.fetch = async (url) => {
              const u = String(url);
              if (u.includes('wanderlog.com/view/readable123')) {
                const html = '<html><head><meta property="og:title" content="Pacific Northwest Trip" /></head><body>' +
                  '<script id="__NEXT_DATA__" type="application/json">' +
                  JSON.stringify({
                    props: {
                      stops: [
                        { placeName: 'Space Needle', city: 'Seattle', state: 'WA', country: 'US' },
                        { placeName: 'Mount Rainier National Park', state: 'WA', country: 'US' },
                        { iataCode: 'SEA', name: 'Seattle-Tacoma International Airport', lat: 47.45 }
                      ]
                    }
                  }) +
                  '</script></body></html>';
                return { ok: true, status: 200, url: u, text: async () => html };
              }
              if (u.includes('wanderlog.com/plan/private999')) {
                const shellHtml = '<html><head><meta property="og:title" content="Wanderlog: travel planner, vacation & road trip app" /></head>' +
                  '<body><noscript>You need to enable JavaScript to run this app.</noscript><div id="root"></div></body></html>';
                return { ok: true, status: 200, url: u, text: async () => shellHtml };
              }
              return { ok: false, status: 404, url: u, text: async () => '' };
            };
            """
            + self.js_bundle
            + "\n"
            + cls_only
            + """
            (async () => {
              // 1. Verify PlacesTrackerClient defaults activeStatsCircle to null and keeps detail card hidden
              const freshClient = new PlacesTrackerClient({});
              const initialCircle = freshClient.activeStatsCircle;
              freshClient.places = BASE_CATALOG.map(p => ({ ...p, status: 'unvisited' }));
              freshClient.renderStatisticsPage();
              const detailStayHidden = elements['stats-circle-detail'].classList.contains('hidden');
              const helperPrompt = freshClient.buildWanderlogHelperPrompt('Check out https://wanderlog.com/plan/private999/trip-to-paris-and-tokyo');

              // 2. Verify private/unreadable Wanderlog URL fails cleanly with ZERO guessed places (even though 'paris' and 'tokyo' are in the URL!)
              let statePrivate = { places: {}, custom_catalog: [], activity_log: [] };
              const repoPrivate = {
                loadUserState: async () => statePrivate,
                saveUserState: async (next) => { statePrivate = next; }
              };
              const catPrivate = new CatalogService(repoPrivate);
              const gemPrivate = new GeminiAgentService({}, catPrivate, repoPrivate);
              const failRes = await gemPrivate.processPrompt('https://wanderlog.com/plan/private999/trip-to-paris-and-tokyo');

              // 3. Verify readable public Wanderlog URL extracts stops and marks them visited
              let statePub = { places: {}, custom_catalog: [], activity_log: [] };
              const repoPub = {
                loadUserState: async () => statePub,
                saveUserState: async (next) => { statePub = next; }
              };
              const catPub = new CatalogService(repoPub);
              const gemPub = new GeminiAgentService({}, catPub, repoPub);
              const okRes = await gemPub.processPrompt('https://wanderlog.com/view/readable123/pnw-adventure');

              const out = JSON.stringify({
                initialCircle,
                detailStayHidden,
                helperHasUrl: helperPrompt.includes('https://wanderlog.com/plan/private999/trip-to-paris-and-tokyo'),
                failHasError: Boolean(failRes && failRes.error),
                failWanderlogHelp: Boolean(failRes && failRes.wanderlog_help),
                failTrackedCount: Object.keys(statePrivate.places).length,
                okUpdatedIds: (okRes.updated || []).map(u => u.id)
              });
              if (typeof console !== 'undefined' && console.log) console.log(out);
              else if (typeof print !== 'undefined') print(out);
            })();
            """
        )
        res = run_js_eval(harness)
        self.assertIsNone(res["initialCircle"], "Statistics page must default to no circle selected (null)")
        self.assertTrue(res["detailStayHidden"], "#stats-circle-detail must stay hidden when nothing is selected")
        self.assertTrue(res["helperHasUrl"], "Helper prompt builder must auto-insert the user's Wanderlog link")
        self.assertTrue(res["failHasError"], "Unreadable Wanderlog link must fail cleanly with an error")
        self.assertTrue(res["failWanderlogHelp"], "Unreadable Wanderlog link must set wanderlog_help=True")
        self.assertEqual(res["failTrackedCount"], 0, "Unreadable Wanderlog link must NEVER guess places from URL words")
        self.assertIn("wonder:space_needle", res["okUpdatedIds"])
        self.assertIn("np:mount_rainier", res["okUpdatedIds"])
        self.assertIn("airport:SEA", res["okUpdatedIds"])


if __name__ == "__main__":
    unittest.main()
