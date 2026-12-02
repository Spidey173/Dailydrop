/**
 * DailyDrop — Pure Payment Verification Response Interpreter & Retry Controller
 * Loaded via <script src="/static/js/payment-verify.js"> (CSP-safe, zero inline handlers).
 */
(function (root) {
    "use strict";

    /**
     * Interpret the HTTP status and JSON body returned by POST /api/verify-payment.
     *
     * @param {number} httpStatus
     * @param {object} data
     * @param {string} [fallbackPaymentId]
     * @returns {{ kind: string, title: string, message: string, retryable: boolean, paymentId: string }}
     */
    function interpretVerifyResponse(httpStatus, data, fallbackPaymentId) {
        const safeData = data && typeof data === "object" ? data : {};
        const paymentId = String(safeData.payment_id || fallbackPaymentId || "");
        const idDisplay = paymentId || "unavailable";

        if (httpStatus === 200 && safeData.success === true) {
            return {
                kind: "success",
                title: "Payment Confirmed",
                message: safeData.message || "Payment verified and order placed successfully!",
                retryable: false,
                paymentId: paymentId,
            };
        }

        if (httpStatus === 503 || safeData.retryable === true) {
            return {
                kind: "retry",
                title: "Order Confirmation Delayed",
                message:
                    "Your payment was received. We hit a temporary issue confirming your order. " +
                    "Click Retry, or check My Orders in a minute. Payment ID: " +
                    idDisplay,
                retryable: true,
                paymentId: paymentId,
            };
        }

        if (httpStatus === 500 || safeData.refund_status === "FAILED") {
            return {
                kind: "contact_support",
                title: "Action Required — Contact Support",
                message:
                    "Your payment was captured but we could not record the outcome. " +
                    "Please contact support with Payment ID " +
                    idDisplay +
                    ".",
                retryable: false,
                paymentId: paymentId,
            };
        }

        if (
            (httpStatus === 400 || httpStatus === 403 || httpStatus === 422) &&
            safeData.refund_status === "INITIATED"
        ) {
            return {
                kind: "refund_initiated",
                title: "Refund Initiated",
                message:
                    "We couldn't fulfil your order, a refund has been initiated. Payment ID " +
                    idDisplay +
                    ".",
                retryable: false,
                paymentId: paymentId,
            };
        }

        return {
            kind: "failed",
            title: "Unable to Complete Order",
            message: safeData.message || safeData.error || "Please try again or contact support.",
            retryable: false,
            paymentId: paymentId,
        };
    }

    const api = { interpretVerifyResponse: interpretVerifyResponse };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    }
    if (root && typeof root === "object") {
        root.PaymentVerify = api;
        root.interpretVerifyResponse = interpretVerifyResponse;
    }
})(typeof globalThis !== "undefined" ? globalThis : this);
