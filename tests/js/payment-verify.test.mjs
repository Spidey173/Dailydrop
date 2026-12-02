import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { interpretVerifyResponse } = require("../../static/js/payment-verify.js");

test("200 + success maps to kind 'success'", () => {
    const res = interpretVerifyResponse(200, {
        success: true,
        order_id: 42,
        payment_id: "pay_ok_123",
        message: "Payment verified and order placed successfully!",
    });
    assert.equal(res.kind, "success");
    assert.equal(res.retryable, false);
    assert.equal(res.paymentId, "pay_ok_123");
});

test("503 maps to kind 'retry' with payment ID and never 'Payment verification failed'", () => {
    const res = interpretVerifyResponse(503, {
        success: false,
        retryable: true,
        payment_id: "pay_503_abc",
        message: "Temporary database issue confirming your order.",
    });
    assert.equal(res.kind, "retry");
    assert.equal(res.retryable, true);
    assert.equal(res.paymentId, "pay_503_abc");
    assert.match(res.message, /Your payment was received/i);
    assert.match(res.message, /Retry/i);
    assert.match(res.message, /pay_503_abc/);
    assert.doesNotMatch(res.message, /Payment verification failed/i);
});

test("retryable: true on non-503 status still maps to kind 'retry'", () => {
    const res = interpretVerifyResponse(
        502,
        { success: false, retryable: true },
        "pay_fallback_502"
    );
    assert.equal(res.kind, "retry");
    assert.equal(res.retryable, true);
    assert.equal(res.paymentId, "pay_fallback_502");
});

test("500 or refund_status FAILED maps to kind 'contact_support'", () => {
    const res500 = interpretVerifyResponse(500, {
        success: false,
        refund_status: "FAILED",
        payment_id: "pay_500_xyz",
    });
    assert.equal(res500.kind, "contact_support");
    assert.equal(res500.retryable, false);
    assert.equal(res500.paymentId, "pay_500_xyz");
    assert.match(res500.message, /contact support/i);
    assert.match(res500.message, /pay_500_xyz/);
    assert.doesNotMatch(res500.message, /Payment verification failed/i);

    const resFailedStatus = interpretVerifyResponse(
        502,
        { success: false, refund_status: "FAILED", payment_id: "pay_fail_999" }
    );
    assert.equal(resFailedStatus.kind, "contact_support");
});

test("400/403/422 with refund_status INITIATED maps to kind 'refund_initiated'", () => {
    for (const status of [400, 403, 422]) {
        const res = interpretVerifyResponse(status, {
            success: false,
            refund_status: "INITIATED",
            payment_id: `pay_ref_${status}`,
        });
        assert.equal(res.kind, "refund_initiated");
        assert.equal(res.retryable, false);
        assert.equal(res.paymentId, `pay_ref_${status}`);
        assert.match(res.message, /refund has been initiated/i);
        assert.match(res.message, new RegExp(`pay_ref_${status}`));
        assert.doesNotMatch(res.message, /Payment verification failed/i);
    }
});

test("other non-success responses map to kind 'failed' with server message", () => {
    const res = interpretVerifyResponse(400, {
        success: false,
        message: "Invalid payment signature. Transaction rejected.",
    });
    assert.equal(res.kind, "failed");
    assert.equal(res.retryable, false);
    assert.equal(res.message, "Invalid payment signature. Transaction rejected.");
});
