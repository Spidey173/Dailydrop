/**
 * DailyDrop — CSP-Safe Event Delegation & Image Fallback Handler
 * Replaces inline event handlers (onclick, onsubmit, onchange, onkeyup, oninput, onerror)
 * so script-src works strictly without 'unsafe-inline'.
 */
(function () {
    "use strict";

    // 1. Capture-phase image error fallback (replaces onerror="this.src=...")
    document.addEventListener(
        "error",
        function (e) {
            const target = e.target;
            if (!target || target.tagName !== "IMG") return;
            const fallback = target.getAttribute("data-fallback-src");
            if (fallback) {
                target.removeAttribute("data-fallback-src");
                target.src = fallback;
            }
        },
        true
    );

    // 2. Dynamic progress bar widths (replaces inline Jinja style="width: ...%")
    function applyDynamicProgressBars() {
        document.querySelectorAll(".progress-bar-fill[data-progress]").forEach(function (el) {
            const pct = el.getAttribute("data-progress");
            if (pct !== null && pct !== "") {
                el.style.width = pct + "%";
            }
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", applyDynamicProgressBars);
    } else {
        applyDynamicProgressBars();
    }

    // 3. Delegated click handler (data-action)
    document.addEventListener("click", function (e) {
        const el = e.target.closest("[data-action]");
        if (!el) return;

        if (el.getAttribute("data-stop-propagation") === "true") {
            e.stopPropagation();
        }

        const action = el.getAttribute("data-action");
        switch (action) {
            // --- Storefront / Category / Cart / Wishlist / Modal ---
            case "scroll-top":
                if (typeof window.scrollToTop === "function") {
                    window.scrollToTop();
                } else {
                    window.scrollTo({ top: 0, behavior: "smooth" });
                }
                break;
            case "show-details":
                if (typeof window.showDetails === "function") {
                    window.showDetails(
                        el.getAttribute("data-title") || "",
                        parseFloat(el.getAttribute("data-price") || "0"),
                        el.getAttribute("data-img") || "",
                        el.getAttribute("data-cat") || ""
                    );
                }
                break;
            case "add-to-cart":
                if (typeof window.addToCart === "function") {
                    window.addToCart(
                        el.getAttribute("data-title") || "",
                        parseFloat(el.getAttribute("data-price") || "0"),
                        el.getAttribute("data-img") || "",
                        e
                    );
                }
                break;
            case "change-quantity":
                if (typeof window.changeQuantity === "function") {
                    window.changeQuantity(
                        el.getAttribute("data-title") || "",
                        parseInt(el.getAttribute("data-delta") || "0", 10),
                        parseFloat(el.getAttribute("data-price") || "0"),
                        el.getAttribute("data-img") || "",
                        e
                    );
                }
                break;
            case "toggle-wishlist":
                if (typeof window.toggleWishlist === "function") {
                    window.toggleWishlist(
                        parseInt(el.getAttribute("data-product-id") || "0", 10),
                        e,
                        el.getAttribute("data-title") || undefined
                    );
                }
                break;
            case "remove-from-wishlist-page":
                if (typeof window.removeFromWishlistPage === "function") {
                    window.removeFromWishlistPage(parseInt(el.getAttribute("data-product-id") || "0", 10), el);
                }
                break;
            case "move-to-cart-from-wishlist":
                if (typeof window.moveToCartFromWishlist === "function") {
                    window.moveToCartFromWishlist(
                        el.getAttribute("data-title") || "",
                        parseFloat(el.getAttribute("data-price") || "0"),
                        el.getAttribute("data-img") || "",
                        parseInt(el.getAttribute("data-product-id") || "0", 10),
                        el
                    );
                }
                break;
            case "select-subcategory":
                if (typeof window.selectSubcategory === "function") {
                    window.selectSubcategory(el.getAttribute("data-subcategory") || "all");
                }
                break;
            case "update-modal-qty":
                if (typeof window.updateModalQuantity === "function") {
                    window.updateModalQuantity(parseInt(el.getAttribute("data-delta") || "0", 10));
                }
                break;
            case "add-modal-to-cart":
                if (typeof window.addModalItemToCart === "function") {
                    window.addModalItemToCart();
                }
                break;
            case "proceed-to-checkout":
                if (typeof window.proceedToCheckout === "function") {
                    window.proceedToCheckout();
                }
                break;
            case "cart-decrease-qty":
                if (typeof window.decreaseQuantity === "function") {
                    window.decreaseQuantity(el.getAttribute("data-name") || "");
                }
                break;
            case "cart-increase-qty":
                if (typeof window.increaseQuantity === "function") {
                    window.increaseQuantity(el.getAttribute("data-name") || "");
                }
                break;
            case "cart-remove-item":
                if (typeof window.removeItem === "function") {
                    window.removeItem(el.getAttribute("data-name") || "");
                }
                break;
            case "set-payment-method":
                if (typeof window.setPaymentMethod === "function") {
                    window.setPaymentMethod(el.getAttribute("data-method") || "online");
                }
                break;
            case "retry-payment-verify":
                if (typeof window.retryPaymentVerification === "function") {
                    window.retryPaymentVerification();
                }
                break;
            case "execute-command":
                if (typeof window.executeCommand === "function") {
                    window.executeCommand(parseInt(el.getAttribute("data-index") || "0", 10));
                }
                break;

            // --- Admin Dashboard / Orders / Inquiries / Modals ---
            case "export-bi-csv":
                if (typeof window.exportBIDossierCSV === "function") window.exportBIDossierCSV();
                break;
            case "export-analytics-json":
                if (typeof window.exportAnalyticsJSON === "function") window.exportAnalyticsJSON();
                break;
            case "open-add-modal":
                if (typeof window.openAddModal === "function") window.openAddModal();
                break;
            case "close-add-modal":
                if (typeof window.closeAddModal === "function") window.closeAddModal();
                break;
            case "close-edit-modal":
                if (typeof window.closeEditModal === "function") window.closeEditModal();
                break;
            case "switch-admin-tab":
                if (typeof window.switchAdminTab === "function") {
                    window.switchAdminTab(el.getAttribute("data-tab") || "overview");
                }
                break;
            case "switch-admin-tab-low-stock":
                if (typeof window.switchAdminTab === "function") window.switchAdminTab("catalog");
                if (typeof window.toggleLowStockFilter === "function") window.toggleLowStockFilter(el);
                break;
            case "switch-tab":
                if (typeof window.switchTab === "function") {
                    window.switchTab(el.getAttribute("data-tab") || "");
                }
                break;
            case "toggle-low-stock":
                if (typeof window.toggleLowStockFilter === "function") window.toggleLowStockFilter(el);
                break;
            case "enable-price-edit":
                if (typeof window.enablePriceEdit === "function") {
                    window.enablePriceEdit(
                        el,
                        parseInt(el.getAttribute("data-product-id") || "0", 10),
                        parseFloat(el.getAttribute("data-price") || "0")
                    );
                }
                break;
            case "open-edit-modal":
                if (typeof window.openEditModalFromRow === "function") {
                    window.openEditModalFromRow(parseInt(el.getAttribute("data-product-id") || "0", 10));
                }
                break;
            case "delete-product":
                if (typeof window.deleteProduct === "function") {
                    window.deleteProduct(parseInt(el.getAttribute("data-product-id") || "0", 10), el);
                }
                break;
            case "change-page":
                if (typeof window.changePage === "function") {
                    window.changePage(parseInt(el.getAttribute("data-delta") || "0", 10));
                }
                break;
            case "delete-message":
                if (typeof window.deleteMessage === "function") {
                    window.deleteMessage(parseInt(el.getAttribute("data-msg-id") || "0", 10), el);
                }
                break;
            case "delete-inquiry":
                if (typeof window.deleteInquiry === "function") {
                    window.deleteInquiry(parseInt(el.getAttribute("data-msg-id") || "0", 10), el);
                }
                break;
            case "audience-overlay-click":
                if (typeof window.handleAudienceOverlayClick === "function") {
                    window.handleAudienceOverlayClick(e);
                }
                break;
            case "open-audience-modal":
                if (typeof window.openCustomerAudienceModal === "function") {
                    window.openCustomerAudienceModal(el.getAttribute("data-segment") || "all");
                }
                break;
            case "close-audience-modal":
                if (typeof window.closeCustomerAudienceModal === "function") window.closeCustomerAudienceModal();
                break;
            case "filter-audience-segment":
                if (typeof window.filterAudienceSegment === "function") {
                    window.filterAudienceSegment(el.getAttribute("data-segment") || "all");
                }
                break;
            case "export-audience-csv":
                if (typeof window.exportAudienceCsv === "function") window.exportAudienceCsv();
                break;
            case "open-sql-lab":
                if (typeof window.openSqlLabModal === "function") window.openSqlLabModal();
                break;
            case "close-sql-lab":
                if (typeof window.closeSqlLabModal === "function") window.closeSqlLabModal();
                break;
            case "show-sql-query":
                if (typeof window.showSqlQuery === "function") {
                    window.showSqlQuery(el.getAttribute("data-query") || "rfm");
                }
                break;
            case "scroll-to-element":
                if (typeof window.scrollToElement === "function") {
                    window.scrollToElement(el.getAttribute("data-target") || "");
                }
                break;
            case "trigger-traffic-pulse":
                if (typeof window.triggerTrafficPulse === "function") window.triggerTrafficPulse(el);
                break;
            case "set-chart-range":
                if (typeof window.setChartTimeRange === "function") {
                    window.setChartTimeRange(parseInt(el.getAttribute("data-days") || "30", 10), el);
                }
                break;
            case "set-order-filter":
                if (typeof window.setFilter === "function") {
                    window.setFilter(el.getAttribute("data-filter") || "all", el);
                }
                break;
            default:
                break;
        }
    });

    // 4. Delegated change handler (data-change-action)
    document.addEventListener("change", function (e) {
        const el = e.target.closest("[data-change-action]");
        if (!el) return;
        const action = el.getAttribute("data-change-action");
        if (action === "filter-products" && typeof window.filterProducts === "function") {
            window.filterProducts();
        } else if (action === "filter-audience-table" && typeof window.filterAudienceTable === "function") {
            window.filterAudienceTable();
        } else if (action === "update-order-status" && typeof window.updateOrderStatus === "function") {
            window.updateOrderStatus(parseInt(el.getAttribute("data-order-id") || "0", 10), el.value, el);
        } else if (action === "update-city-sla" && typeof window.updateCitySlaBadge === "function") {
            window.updateCitySlaBadge(el.value);
        }
    });

    // 5. Delegated input handler (data-input-action)
    document.addEventListener("input", function (e) {
        const el = e.target.closest("[data-input-action]");
        if (!el) return;
        const action = el.getAttribute("data-input-action");
        if (action === "stock-slider-change" && typeof window.onStockSliderChange === "function") {
            window.onStockSliderChange(parseInt(el.getAttribute("data-product-id") || "0", 10), el.value);
        }
    });

    // 6. Delegated keyup handler (data-keyup-action)
    document.addEventListener("keyup", function (e) {
        const el = e.target.closest("[data-keyup-action]");
        if (!el) return;
        const action = el.getAttribute("data-keyup-action");
        if (action === "filter-products" && typeof window.filterProducts === "function") {
            window.filterProducts();
        } else if (action === "filter-messages" && typeof window.filterMessages === "function") {
            window.filterMessages();
        } else if (action === "filter-audience-table" && typeof window.filterAudienceTable === "function") {
            window.filterAudienceTable();
        } else if (action === "filter-inquiries" && typeof window.filterInquiries === "function") {
            window.filterInquiries();
        } else if (action === "filter-orders" && typeof window.filterOrders === "function") {
            window.filterOrders();
        }
    });

    // 7. Delegated submit handler (data-submit-action)
    document.addEventListener("submit", function (e) {
        const form = e.target.closest("[data-submit-action]");
        if (!form) return;
        const action = form.getAttribute("data-submit-action");
        if (action === "handle-add-product" && typeof window.handleAddProduct === "function") {
            window.handleAddProduct(e);
        } else if (action === "handle-edit-product" && typeof window.handleEditProduct === "function") {
            window.handleEditProduct(e);
        } else if (action === "place-order" && typeof window.placeOrder === "function") {
            window.placeOrder(e);
        }
    });
})();
