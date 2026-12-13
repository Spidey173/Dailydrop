import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const require = createRequire(import.meta.url);
const { csrfFetch } = require("../../static/js/admin/common.js");

function withMockEnv({ metaToken = null, windowToken = null }, fn) {
    const origDoc = globalThis.document;
    const origWin = globalThis.window;
    const origFetch = globalThis.fetch;

    const calls = [];
    globalThis.document = {
        querySelector(sel) {
            if (sel === 'meta[name="csrf-token"]' && metaToken !== null) {
                return { getAttribute: () => metaToken };
            }
            return null;
        },
    };
    globalThis.window = windowToken !== null ? { CSRF_TOKEN: windowToken } : {};
    globalThis.fetch = async (url, opts) => {
        calls.push({ url, opts });
        return { ok: true, status: 200 };
    };

    return Promise.resolve()
        .then(() => fn(calls))
        .finally(() => {
            globalThis.document = origDoc;
            globalThis.window = origWin;
            globalThis.fetch = origFetch;
        });
}

test("csrfFetch injects X-CSRFToken from meta tag first, then window.CSRF_TOKEN, on POST/PUT/PATCH/DELETE", async () => {
    await withMockEnv({ metaToken: "meta_tok_123", windowToken: "win_tok_456" }, async (calls) => {
        for (const method of ["POST", "PUT", "PATCH", "DELETE"]) {
            await csrfFetch("/api/v1/admin/test", { method, headers: { "Content-Type": "application/json" } });
        }
        assert.equal(calls.length, 4);
        for (const call of calls) {
            assert.equal(call.opts.headers["X-CSRFToken"], "meta_tok_123");
            assert.equal(call.opts.headers["Content-Type"], "application/json");
        }
    });

    await withMockEnv({ metaToken: null, windowToken: "win_tok_fallback_789" }, async (calls) => {
        await csrfFetch("/api/v1/admin/test", { method: "POST" });
        assert.equal(calls.length, 1);
        assert.equal(calls[0].opts.headers["X-CSRFToken"], "win_tok_fallback_789");
    });
});

test("csrfFetch does NOT inject X-CSRFToken on GET or default method", async () => {
    await withMockEnv({ metaToken: "meta_tok_123", windowToken: "win_tok_456" }, async (calls) => {
        await csrfFetch("/api/v1/admin/analytics");
        await csrfFetch("/api/v1/admin/analytics", { method: "GET" });
        assert.equal(calls.length, 2);
        assert.equal(calls[0].opts.headers, undefined);
        assert.equal(calls[1].opts.headers, undefined);
    });
});

/**
 * Deliberate allowlist of standalone storefront/page files that do not load admin/common.js
 * and explicitly attach 'X-CSRFToken' on every mutating fetch() call.
 */
const ALLOWED_RAW_MUTATING_FETCH_FILES = new Set([
    "static/js/admin/common.js", // defines csrfFetch wrapper itself (calls fetch(url, opts))
    "static/js/wishlist.js", // storefront script; explicitly sets X-CSRFToken on toggle/remove
    "templates/payment.html", // checkout page; explicitly sets X-CSRFToken on /api/v1/* checkout/payment calls
    "templates/orders.html", // orders page; explicitly sets X-CSRFToken on /api/v1/orders/*/delivery-sync
    "templates/login.html", // login page; explicitly sets X-CSRFToken + csrf_token on auth.login
    "templates/admin_inquiries.html", // standalone inquiries page without common.js; explicitly sets X-CSRFToken
    "templates/admin_orders.html", // standalone orders page without common.js; explicitly sets X-CSRFToken
]);

function walkFiles(dir, exts, out = []) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
            if (entry.name === "vendor") continue;
            walkFiles(full, exts, out);
        } else if (exts.has(path.extname(entry.name))) {
            out.push(full);
        }
    }
    return out;
}

test("static audit: no raw mutating fetch() exists outside csrfFetch and documented CSRF-hardened allowlist", () => {
    const files = [
        ...walkFiles(path.join(REPO_ROOT, "static", "js"), new Set([".js"])),
        ...walkFiles(path.join(REPO_ROOT, "templates"), new Set([".html"])),
    ];

    const violations = [];
    // Matches bare `fetch(` (not `csrfFetch(` or `window.fetch` assignment)
    const rawFetchRe = /(?<![A-Za-z0-9_$.])fetch\s*\(/g;
    const mutatingMethodRe = /method\s*:\s*['"`](POST|PUT|PATCH|DELETE)['"`]/i;

    for (const file of files) {
        const rel = path.relative(REPO_ROOT, file).split(path.sep).join("/");
        const text = fs.readFileSync(file, "utf8");

        let match;
        while ((match = rawFetchRe.exec(text)) !== null) {
            const windowSlice = text.slice(match.index, match.index + 500);
            if (!mutatingMethodRe.test(windowSlice)) continue;

            const lineNo = text.slice(0, match.index).split("\n").length;
            if (!ALLOWED_RAW_MUTATING_FETCH_FILES.has(rel)) {
                violations.push(`${rel}:${lineNo}: raw mutating fetch() outside csrfFetch`);
            } else if (rel !== "static/js/admin/common.js" && !/X-CSRFToken/i.test(windowSlice)) {
                violations.push(`${rel}:${lineNo}: allowlisted mutating fetch() is missing X-CSRFToken header`);
            }
        }
    }

    assert.deepEqual(violations, [], "Found unguarded raw mutating fetch() calls:\n" + violations.join("\n"));
});
