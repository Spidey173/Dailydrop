// Global CSRF Token Retrieval Helper
function getCsrfToken() {
    return window.CSRF_TOKEN || document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
}

// Automatically attach X-CSRFToken to mutating same-origin fetch requests
if (typeof window !== 'undefined' && window.fetch) {
    const _origFetch = window.fetch;
    window.fetch = function(input, init) {
        init = init || {};
        const method = (init.method || 'GET').toUpperCase();
        if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
            const token = getCsrfToken();
            if (token) {
                if (init.headers instanceof Headers) {
                    if (!init.headers.has('X-CSRFToken')) init.headers.append('X-CSRFToken', token);
                } else if (Array.isArray(init.headers)) {
                    init.headers.push(['X-CSRFToken', token]);
                } else {
                    init.headers = Object.assign({}, init.headers, { 'X-CSRFToken': token });
                }
            }
        }
        return _origFetch.call(this, input, init);
    };
}

// Check if user is logged in
function isUserLoggedIn() {
    if (typeof window.IS_USER_LOGGED_IN === 'boolean') {
        return window.IS_USER_LOGGED_IN;
    }
    // Check cookie
    if (document.cookie.split(';').some(item => item.trim() === 'is_logged_in=true' || item.trim().startsWith('is_logged_in=true'))) {
        return true;
    }
    // Check DOM elements rendered for authenticated session
    if (document.querySelector('a[href*="/logout"]') || document.querySelector('a[href*="logout"]') || document.querySelector('.welcome-text')) {
        return true;
    }
    return false;
}

function showGuestLoginAlert() {
    let notification = document.getElementById('cart-notification');
    if (!notification) {
      notification = document.createElement('div');
      notification.id = 'cart-notification';
      notification.className = 'notification';
      document.body.appendChild(notification);
    }
    notification.style.borderColor = '#ef4444';
    notification.innerHTML = `<i class="fas fa-lock" style="color: #ef4444;"></i> <span>Please <strong>Log In</strong> to use cart!</span>`;
    notification.classList.add('show');
    setTimeout(() => {
      window.location.href = "/login?next=" + encodeURIComponent(window.location.pathname);
    }, 1000);
}

// Authoritative Cart Self-Healing & Catalog Price Reconciliation Engine
function reconcileCartWithCatalog() {
  const catalog = (window.productsDB && window.productsDB.length > 0)
    ? window.productsDB
    : ((window.serverInitialProducts && window.serverInitialProducts.length > 0)
      ? window.serverInitialProducts
      : null);

  let cart = JSON.parse(localStorage.getItem('cart')) || [];
  if (!Array.isArray(cart) || cart.length === 0) return false;

  let changed = false;

  cart = cart.map(item => {
    let price = parseFloat(item.price) || 0;
    let qty = Math.max(1, parseInt(item.quantity) || 1);

    if (catalog && catalog.length > 0) {
      const match = catalog.find(p => {
        const title = (p.title || p.name || '').trim().toLowerCase();
        const itemTitle = (item.name || '').trim().toLowerCase();
        const pId = p.product_id || p.id;
        const itemId = item.product_id || item.id;
        return (itemId && pId && String(itemId) === String(pId)) || (title && itemTitle && title === itemTitle);
      });

      if (match) {
        const catalogPrice = Number(match.price);
        if (typeof catalogPrice === 'number' && catalogPrice > 0 && Math.abs(price - catalogPrice) > 0.001) {
          console.info(`[Cart Healing] Reconciled price for "${item.name}": Rs. ${price} -> Rs. ${catalogPrice}`);
          price = catalogPrice;
          changed = true;
        }
        if (match.image && (!item.image || item.image.includes('placeholder'))) {
          item.image = match.image || match.image_path;
          changed = true;
        }
        if ((match.product_id || match.id) && !item.product_id) {
          item.product_id = match.product_id || match.id;
          changed = true;
        }
      }
    }

    if (item.price !== price || item.quantity !== qty) {
      item.price = price;
      item.quantity = qty;
      changed = true;
    }

    return item;
  });

  if (changed) {
    localStorage.setItem('cart', JSON.stringify(cart));
  }
  return changed;
}

// Shared single-flight catalog fetch from API with pagination support
async function fetchAuthoritativeCatalog() {
  if (window.productsDB && window.productsDB.length > 0) {
    return window.productsDB;
  }
  if (window._catalogSyncPromise) {
    return window._catalogSyncPromise;
  }

  window._catalogSyncPromise = (async () => {
    try {
      let page = 1;
      let totalPages = 1;
      let allProducts = [];

      while (page <= totalPages) {
        const res = await fetch(`/api/v1/products?page=${page}&per_page=500`);
        if (!res.ok) break;
        const data = await res.json();
        const prods = (data && (data.products || (Array.isArray(data) ? data : []))) || [];
        allProducts = allProducts.concat(prods);
        totalPages = (data && data.pagination && data.pagination.total_pages)
          ? data.pagination.total_pages
          : ((data && data.pages) ? data.pages : 1);
        page++;
      }

      if (allProducts.length > 0) {
        window.productsDB = allProducts.map(p => ({
          id: p.product_id || p.id,
          product_id: p.product_id || p.id,
          title: p.name || p.title,
          name: p.name || p.title,
          category: p.category,
          subcategory: p.subcategory || '',
          price: parseFloat(p.price || 0),
          image: p.image_path || p.image || '/static/product-placeholder.svg',
          description: p.description || ''
        }));
        document.dispatchEvent(new CustomEvent('productsSynced', { detail: window.productsDB }));
      }
      return window.productsDB || [];
    } catch (e) {
      // offline / deferred fallback
      return [];
    } finally {
      window._catalogSyncPromise = null;
    }
  })();

  return window._catalogSyncPromise;
}

// Background asynchronous catalog fetch from API to guarantee client-side healing
async function ensureCatalogAndReconcileCart() {
  const cart = JSON.parse(localStorage.getItem('cart')) || [];
  if (!Array.isArray(cart) || cart.length === 0) {
    return;
  }

  if (!window.productsDB || window.productsDB.length === 0) {
    const synced = await fetchAuthoritativeCatalog();
    if (synced.length > 0 && reconcileCartWithCatalog()) {
      updateCartCount();
      if (typeof loadCart === 'function') loadCart();
      if (typeof updateProductButtons === 'function') updateProductButtons();
    }
  } else if (reconcileCartWithCatalog()) {
    updateCartCount();
    if (typeof loadCart === 'function') loadCart();
    if (typeof updateProductButtons === 'function') updateProductButtons();
  }
}

// Initial immediate sync pass (only fetches when cart has items)
ensureCatalogAndReconcileCart();


window.addEventListener('storage', () => {
  updateCartCount();
  updateProductButtons();
});

// Parabolic Fly-to-Cart Animation Engine
function animateFlyToCart(imgUrl, originEvtOrEl) {
    const cartTarget = document.querySelector('.cart-icon') || document.getElementById('cart-count');
    if (!cartTarget) return;

    const targetRect = cartTarget.getBoundingClientRect();
    const targetX = targetRect.left + targetRect.width / 2;
    const targetY = targetRect.top + targetRect.height / 2;

    let startX = window.innerWidth / 2;
    let startY = window.innerHeight / 2;

    if (originEvtOrEl instanceof HTMLElement) {
        const rect = originEvtOrEl.getBoundingClientRect();
        startX = rect.left + rect.width / 2;
        startY = rect.top + rect.height / 2;
    } else if (originEvtOrEl && originEvtOrEl.target) {
        const rect = originEvtOrEl.target.getBoundingClientRect();
        startX = rect.left + rect.width / 2;
        startY = rect.top + rect.height / 2;
    } else if (originEvtOrEl && typeof originEvtOrEl.clientX === 'number') {
        startX = originEvtOrEl.clientX;
        startY = originEvtOrEl.clientY;
    } else if (window.event && typeof window.event.clientX === 'number') {
        startX = window.event.clientX;
        startY = window.event.clientY;
    }

    // Create flying thumbnail clone
    const flyEl = document.createElement('div');
    flyEl.className = 'flying-cart-item';
    flyEl.innerHTML = `<img src="${imgUrl}" alt="Fly product" data-fallback-src="/static/product-placeholder.svg" />`;
    
    flyEl.style.left = `${startX - 25}px`;
    flyEl.style.top = `${startY - 25}px`;
    document.body.appendChild(flyEl);

    // Parabolic Bezier Flight (700ms duration)
    const startTime = performance.now();
    const duration = 650;
    const arcControlY = Math.min(startY, targetY) - 120;

    function step(timestamp) {
        const elapsed = timestamp - startTime;
        const progress = Math.min(elapsed / duration, 1);

        const t = progress;
        const currentX = (1 - t) * (1 - t) * startX + 2 * (1 - t) * t * ((startX + targetX) / 2) + t * t * targetX;
        const currentY = (1 - t) * (1 - t) * startY + 2 * (1 - t) * t * arcControlY + t * t * targetY;

        const scale = 1.0 - progress * 0.72;
        const rotate = progress * 420;
        const opacity = progress > 0.88 ? (1 - progress) / 0.12 : 1;

        flyEl.style.left = `${currentX - 25}px`;
        flyEl.style.top = `${currentY - 25}px`;
        flyEl.style.transform = `scale(${scale}) rotate(${rotate}deg)`;
        flyEl.style.opacity = opacity;

        if (progress < 1) {
            requestAnimationFrame(step);
        } else {
            flyEl.remove();
            triggerCartBounce();
        }
    }

    requestAnimationFrame(step);
}

// Bounce Cart Icon and Pulse Numeric Badge
function triggerCartBounce() {
    const cartIcon = document.querySelector('.cart-icon');
    const cartCount = document.getElementById('cart-count');

    if (cartIcon) {
        cartIcon.classList.remove('bounce-cart');
        void cartIcon.offsetWidth; // Trigger reflow
        cartIcon.classList.add('bounce-cart');
    }

    if (cartCount) {
        cartCount.classList.remove('badge-pop');
        void cartCount.offsetWidth; // Trigger reflow
        cartCount.classList.add('badge-pop');
    }
}

function addToCart(productName, productPrice, productImage, evt) {
    if (!isUserLoggedIn()) {
        showGuestLoginAlert();
        return;
    }

    // Launch Parabolic Fly Animation
    animateFlyToCart(productImage, evt || window.event);

    // Authoritative price check
    let numericPrice = parseFloat(productPrice) || 0;
    const catalog = (window.productsDB && window.productsDB.length > 0)
        ? window.productsDB
        : (window.serverInitialProducts || []);
    const match = catalog.find(p => (p.title || p.name || '').trim().toLowerCase() === (productName || '').trim().toLowerCase());
    if (match && typeof match.price === 'number' && match.price > 0) {
        numericPrice = match.price;
    }

    let cart = JSON.parse(localStorage.getItem('cart')) || [];
    const existingItem = cart.find(item => item.name === productName);

    if (existingItem) {
        existingItem.quantity += 1;
        if (numericPrice > 0) existingItem.price = numericPrice;
    } else {
        cart.push({
            name: productName,
            price: numericPrice,
            image: productImage,
            quantity: 1,
            product_id: match ? (match.product_id || match.id) : undefined
        });
    }

    localStorage.setItem('cart', JSON.stringify(cart));
    updateCartCount();
    updateProductButtons();
    showAddedToCartAlert(productName);

    // Broadcast cart change event across all active pages and components
    document.dispatchEvent(new CustomEvent('cartUpdated', { detail: { cart, productName } }));
    window.dispatchEvent(new Event('storage'));
}

function changeQuantity(productName, delta, price, img, event) {
    if (event) event.stopPropagation();
    if (!isUserLoggedIn()) {
        showGuestLoginAlert();
        return;
    }

    if (delta > 0) {
        animateFlyToCart(img, event || window.event);
    }

    // Authoritative price check
    let unitPrice = parseFloat(price) || 0;
    const catalog = (window.productsDB && window.productsDB.length > 0)
        ? window.productsDB
        : (window.serverInitialProducts || []);
    const match = catalog.find(p => (p.title || p.name || '').trim().toLowerCase() === (productName || '').trim().toLowerCase());
    if (match && typeof match.price === 'number' && match.price > 0) {
        unitPrice = match.price;
    }

    let cart = JSON.parse(localStorage.getItem('cart')) || [];
    const existingItem = cart.find(item => item.name === productName);
    
    if (existingItem) {
        existingItem.quantity += delta;
        if (unitPrice > 0) existingItem.price = unitPrice;
        if (existingItem.quantity <= 0) {
            cart = cart.filter(item => item.name !== productName);
        }
    } else if (delta > 0) {
        cart.push({
            name: productName,
            price: unitPrice,
            image: img,
            quantity: 1,
            product_id: match ? (match.product_id || match.id) : undefined
        });
    }
    
    localStorage.setItem('cart', JSON.stringify(cart));
    updateCartCount();
    updateProductButtons();
    
    // Broadcast cart change event across all active pages and components
    document.dispatchEvent(new CustomEvent('cartUpdated', { detail: { cart, productName } }));
    window.dispatchEvent(new Event('storage'));
}

function parseAddToCart(onclickStr) {
    if (!onclickStr) return null;
    const start = onclickStr.indexOf('addToCart(');
    if (start === -1) return null;
    const end = onclickStr.lastIndexOf(')');
    if (end === -1 || end < start) return null;
    const content = onclickStr.substring(start + 10, end);
    
    let args = [];
    let currentArg = '';
    let inQuote = false;
    let quoteChar = '';
    let escaped = false;
    
    for (let i = 0; i < content.length; i++) {
        const char = content[i];
        if (escaped) {
            currentArg += char;
            escaped = false;
        } else if (char === '\\') {
            escaped = true;
        } else if ((char === "'" || char === '"') && !inQuote) {
            inQuote = true;
            quoteChar = char;
        } else if (char === quoteChar && inQuote) {
            inQuote = false;
            quoteChar = '';
        } else if (char === ',' && !inQuote) {
            args.push(currentArg.trim());
            currentArg = '';
        } else {
            currentArg += char;
        }
    }
    args.push(currentArg.trim());
    
    if (args.length >= 3) {
        let name = args[0];
        if ((name.startsWith("'") && name.endsWith("'")) || (name.startsWith('"') && name.endsWith('"'))) {
            name = name.slice(1, -1);
        }
        name = name.replace(/\\'/g, "'").replace(/\\"/g, '"');
        
        let price = parseFloat(args[1]);
        
        let img = args[2];
        if ((img.startsWith("'") && img.endsWith("'")) || (img.startsWith('"') && img.endsWith('"'))) {
            img = img.slice(1, -1);
        }
        
        return { name, price, img };
    }
    return null;
}

function _escapeAttr(str) {
    return String(str || '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function updateProductButtons() {
    const cart = JSON.parse(localStorage.getItem('cart')) || [];

    const addButtons = document.querySelectorAll('[data-action="add-to-cart"]');

    addButtons.forEach(btn => {
        if (btn.closest('.qty-adjuster-container')) {
            return;
        }

        const name = btn.getAttribute('data-title') || '';
        const price = parseFloat(btn.getAttribute('data-price') || '0');
        const img = btn.getAttribute('data-img') || '/static/product-placeholder.svg';
        if (!name) return;

        const originalHtml = btn.innerHTML;
        const originalClass = btn.className;

        const container = document.createElement('div');
        container.className = 'qty-adjuster-container';
        container.setAttribute('data-product-name', name);
        container.setAttribute('data-product-price', price.toString());
        container.setAttribute('data-product-image', img);
        container.setAttribute('data-btn-html', originalHtml);
        container.setAttribute('data-btn-class', originalClass);

        btn.parentNode.insertBefore(container, btn);
        container.appendChild(btn);
    });

    const containers = document.querySelectorAll('.qty-adjuster-container');
    containers.forEach(container => {
        const name = container.getAttribute('data-product-name') || '';
        const price = parseFloat(container.getAttribute('data-product-price') || '0');
        const img = container.getAttribute('data-product-image') || '/static/product-placeholder.svg';
        const btnHtml = container.getAttribute('data-btn-html') || 'ADD';
        const btnClass = container.getAttribute('data-btn-class') || 'add-to-cart-btn';
        const safeNameAttr = _escapeAttr(name);
        const safeImgAttr = _escapeAttr(img);

        const cartItem = cart.find(item => item.name === name);

        if (cartItem && cartItem.quantity > 0) {
            container.innerHTML = `
                <div class="qty-toggle">
                    <button type="button" class="qty-btn" data-action="change-quantity" data-title="${safeNameAttr}" data-delta="-1" data-price="${price}" data-img="${safeImgAttr}">−</button>
                    <span class="qty-val">${cartItem.quantity}</span>
                    <button type="button" class="qty-btn" data-action="change-quantity" data-title="${safeNameAttr}" data-delta="1" data-price="${price}" data-img="${safeImgAttr}">+</button>
                </div>
            `;
        } else {
            container.innerHTML = `
                <button type="button" class="${btnClass}" data-action="add-to-cart" data-title="${safeNameAttr}" data-price="${price}" data-img="${safeImgAttr}">${btnHtml}</button>
            `;
        }
    });
}

function updateCartCount() {
  if (!isUserLoggedIn()) {
      localStorage.removeItem('cart');
      const cartCountEl = document.getElementById('cart-count');
      if (cartCountEl) cartCountEl.textContent = '0';
      const mobileTopBadge = document.getElementById('mobile-top-cart-badge');
      if (mobileTopBadge) {
          mobileTopBadge.textContent = '0';
          mobileTopBadge.style.display = 'none';
      }
      const drawerCartBadge = document.getElementById('drawer-cart-badge');
      if (drawerCartBadge) {
          drawerCartBadge.textContent = '0';
          drawerCartBadge.style.display = 'none';
      }
      const mobileNavBadge = document.getElementById('mobile-nav-cart-badge');
      if (mobileNavBadge) {
          mobileNavBadge.textContent = '0';
          mobileNavBadge.style.display = 'none';
      }
      const floatingBar = document.getElementById('mobileFloatingCartBar');
      if (floatingBar) floatingBar.remove();
      return;
  }
  const cart = JSON.parse(localStorage.getItem('cart')) || [];
  const count = cart.reduce((total, item) => total + (item.quantity || 1), 0);
  const subtotal = cart.reduce((total, item) => total + ((Number(item.price) || 0) * (item.quantity || 1)), 0);

  // Desktop badge
  const cartCountEl = document.getElementById('cart-count');
  if (cartCountEl) {
      cartCountEl.textContent = count;
  }

  // Mobile Top Cart button badge
  const mobileTopBadge = document.getElementById('mobile-top-cart-badge');
  if (mobileTopBadge) {
      mobileTopBadge.textContent = count;
      mobileTopBadge.style.display = count > 0 ? 'flex' : 'none';
  }

  // Drawer Cart link badge
  const drawerCartBadge = document.getElementById('drawer-cart-badge');
  if (drawerCartBadge) {
      drawerCartBadge.textContent = count;
      drawerCartBadge.style.display = count > 0 ? 'inline-block' : 'none';
  }

  // Mobile Bottom Nav badge
  const mobileNavBadge = document.getElementById('mobile-nav-cart-badge');
  if (mobileNavBadge) {
      mobileNavBadge.textContent = count;
      mobileNavBadge.style.display = count > 0 ? 'flex' : 'none';
  }

  // Sync mobile wishlist badges if available
  const desktopWishlist = document.getElementById('wishlist-count');
  const mobileWishlist = document.getElementById('mobile-nav-wishlist-badge');
  const drawerWishlist = document.getElementById('drawer-wishlist-badge');
  if (desktopWishlist) {
      const wCount = parseInt(desktopWishlist.textContent) || 0;
      if (mobileWishlist) {
          mobileWishlist.textContent = wCount;
          mobileWishlist.style.display = wCount > 0 ? 'flex' : 'none';
      }
      if (drawerWishlist) {
          drawerWishlist.textContent = wCount;
          drawerWishlist.style.display = wCount > 0 ? 'inline-block' : 'none';
      }
  }

  // Modern Quick-Commerce Floating Mini-Cart Bar
  updateMobileFloatingCart(count, subtotal);
}

function updateMobileFloatingCart(count, subtotal) {
  const currentPath = window.location.pathname;
  // Don't show floating cart on cart, payment, or admin pages
  if (currentPath.includes('/cart') || currentPath.includes('/payment') || currentPath.includes('/admin')) {
      const existing = document.getElementById('mobileFloatingCartBar');
      if (existing) existing.remove();
      return;
  }

  let floatingBar = document.getElementById('mobileFloatingCartBar');
  if (count <= 0) {
      if (floatingBar) floatingBar.remove();
      return;
  }

  if (!floatingBar) {
      floatingBar = document.createElement('a');
      floatingBar.id = 'mobileFloatingCartBar';
      floatingBar.className = 'mobile-floating-cart-bar';
      floatingBar.href = '/cart';
      document.body.appendChild(floatingBar);
  }

  floatingBar.innerHTML = `
      <div class="floating-cart-info">
          <div class="floating-cart-icon-wrap">
              <i class="fas fa-shopping-basket"></i>
          </div>
          <div class="floating-cart-text">
              <span class="floating-cart-count">${count} Item${count > 1 ? 's' : ''} Added</span>
              <span class="floating-cart-subtotal">Rs. ${subtotal.toFixed(2)}</span>
          </div>
      </div>
      <div class="floating-cart-action">
          View Cart <i class="fas fa-arrow-right"></i>
      </div>
  `;
}

function initMobileExperience() {
  const currentPath = window.location.pathname;
  if (currentPath.includes('/admin')) return;

  const isHome = currentPath === '/' || currentPath.includes('/intro');
  const isCategory = ['/categories', '/category', '/vegetables', '/dairy_breakfast', '/snacks', '/baby_care', '/personal_care', '/household_items', '/home_kitchen', '/grocery', '/beverages', '/frozen_foods'].some(p => currentPath.includes(p));
  const isWishlist = currentPath.includes('/wishlist');
  const isOrders = currentPath.includes('/orders');
  const isCart = currentPath.includes('/cart');
  const isAbout = currentPath.includes('/about');
  const isContact = currentPath.includes('/contact');
  const isFaqs = currentPath.includes('/faqs');
  const loggedIn = isUserLoggedIn();

  // 1. Render Mobile Top Header Controls ("Three -" Hamburger Menu) inside .navbar-container
  const navbarContainer = document.querySelector('.navbar-container');
  if (navbarContainer && !document.getElementById('mobileHeaderControls')) {
      const controls = document.createElement('div');
      controls.className = 'mobile-header-controls';
      controls.id = 'mobileHeaderControls';
      controls.innerHTML = `
          <button class="mobile-hamburger-btn" id="mobileHamburgerBtn" aria-label="Open navigation menu" type="button">
              <span class="bar"></span>
              <span class="bar"></span>
              <span class="bar"></span>
          </button>
      `;
      navbarContainer.appendChild(controls);
  }

  // 2. Render Mobile Bottom Navigation Bar if not already present
  if (!document.getElementById('mobileBottomNav')) {
      const bottomNav = document.createElement('nav');
      bottomNav.id = 'mobileBottomNav';
      bottomNav.className = 'mobile-bottom-nav';
      bottomNav.setAttribute('aria-label', 'Mobile Bottom Navigation');

      bottomNav.innerHTML = `
          <a href="/" class="mobile-nav-item ${isHome ? 'active' : ''}" title="Home">
              <i class="fas fa-house"></i>
              <span>Home</span>
          </a>
          <a href="/categories" class="mobile-nav-item ${isCategory ? 'active' : ''}" title="Categories">
              <i class="fas fa-border-all"></i>
              <span>Categories</span>
          </a>
          <a href="/wishlist" class="mobile-nav-item ${isWishlist ? 'active' : ''}" title="Wishlist">
              <i class="fas fa-heart"></i>
              <span>Wishlist</span>
              <span class="mobile-nav-badge" id="mobile-nav-wishlist-badge" style="display:none;">0</span>
          </a>
          <a href="/orders" class="mobile-nav-item ${isOrders ? 'active' : ''}" title="My Orders">
              <i class="fas fa-box"></i>
              <span>Orders</span>
          </a>
          <a href="/cart" class="mobile-nav-item ${isCart ? 'active' : ''}" title="My Cart">
              <i class="fas fa-shopping-cart"></i>
              <span>Cart</span>
              <span class="mobile-nav-badge" id="mobile-nav-cart-badge" style="display:none;">0</span>
          </a>
      `;
      document.body.appendChild(bottomNav);
  }

  // 3. Render Mobile Slide-Out Drawer (The "Three -" Hamburger Menu Drawer)
  if (!document.getElementById('mobileDrawerNav')) {
      const backdrop = document.createElement('div');
      backdrop.className = 'mobile-drawer-backdrop';
      backdrop.id = 'mobileDrawerBackdrop';
      document.body.appendChild(backdrop);

      const drawer = document.createElement('aside');
      drawer.className = 'mobile-drawer-nav';
      drawer.id = 'mobileDrawerNav';
      drawer.setAttribute('aria-label', 'Mobile Navigation Drawer');

      drawer.innerHTML = `
          <div class="drawer-header">
              <a href="/" class="logo">
                  <i class="fas fa-shopping-basket"></i> Daily<span>Drop</span>
              </a>
              <button class="drawer-close-btn" id="drawerCloseBtn" aria-label="Close navigation menu" type="button">
                  <i class="fas fa-times"></i>
              </button>
          </div>
          <div class="drawer-user-info">
              <div class="drawer-avatar">
                  <i class="fas ${loggedIn ? 'fa-user-check' : 'fa-user'}"></i>
              </div>
              <div class="drawer-user-details">
                  <h5>${loggedIn ? 'Welcome Back!' : 'Welcome to DailyDrop'}</h5>
                  <p>${loggedIn ? 'Simulated Quick Delivery' : 'Log in for orders & wishlist'}</p>
              </div>
          </div>
          <div class="drawer-links-group">
              <a href="/orders" class="drawer-link ${isOrders ? 'active' : ''}">
                  <div class="drawer-link-content">
                      <i class="fas fa-box"></i>
                      <span>My Orders</span>
                  </div>
                  <i class="fas fa-chevron-right" style="font-size: 0.75rem; opacity: 0.5;"></i>
              </a>
              <a href="/wishlist" class="drawer-link ${isWishlist ? 'active' : ''}">
                  <div class="drawer-link-content">
                      <i class="fas fa-heart"></i>
                      <span>Wishlist</span>
                  </div>
                  <span class="drawer-badge" id="drawer-wishlist-badge" style="display: none;">0</span>
              </a>
              <a href="/cart" class="drawer-link ${isCart ? 'active' : ''}">
                  <div class="drawer-link-content">
                      <i class="fas fa-shopping-cart"></i>
                      <span>My Cart</span>
                  </div>
                  <span class="drawer-badge" id="drawer-cart-badge" style="display: none;">0</span>
              </a>
          </div>
          <div class="drawer-divider"></div>
          <div class="drawer-links-group">
              <a href="/about-us" class="drawer-link ${isAbout ? 'active' : ''}">
                  <div class="drawer-link-content">
                      <i class="fas fa-info-circle"></i>
                      <span>About Us</span>
                  </div>
              </a>
              <a href="/contact-us" class="drawer-link ${isContact ? 'active' : ''}">
                  <div class="drawer-link-content">
                      <i class="fas fa-envelope"></i>
                      <span>Contact Us</span>
                  </div>
              </a>
              <a href="/faqs" class="drawer-link ${isFaqs ? 'active' : ''}">
                  <div class="drawer-link-content">
                      <i class="fas fa-question-circle"></i>
                      <span>FAQs & Help</span>
                  </div>
              </a>
          </div>
          ${loggedIn ? `
              <a href="/logout" class="drawer-auth-btn logout">
                  <i class="fas fa-sign-out-alt"></i> Logout
              </a>
          ` : `
              <a href="/login" class="drawer-auth-btn login">
                  <i class="fas fa-sign-in-alt"></i> Login / Sign Up
              </a>
          `}
      `;
      document.body.appendChild(drawer);
  }

  // Always bind drawer event listeners (works for both SSR and dynamically rendered drawer)
  const drawer = document.getElementById('mobileDrawerNav');
  const backdrop = document.getElementById('mobileDrawerBackdrop');
  const hamburgerBtn = document.getElementById('mobileHamburgerBtn');
  const drawerCloseBtn = document.getElementById('drawerCloseBtn');

  const openDrawer = () => {
      drawer?.classList.add('show');
      backdrop?.classList.add('show');
      document.body.style.overflow = 'hidden';
  };

  const closeDrawer = () => {
      drawer?.classList.remove('show');
      backdrop?.classList.remove('show');
      document.body.style.overflow = '';
  };

  if (hamburgerBtn && !hamburgerBtn.dataset.bound) {
      hamburgerBtn.dataset.bound = 'true';
      hamburgerBtn.addEventListener('click', (e) => {
          e.preventDefault();
          e.stopPropagation();
          openDrawer();
      });
  }

  if (drawerCloseBtn && !drawerCloseBtn.dataset.bound) {
      drawerCloseBtn.dataset.bound = 'true';
      drawerCloseBtn.addEventListener('click', (e) => {
          e.preventDefault();
          e.stopPropagation();
          closeDrawer();
      });
  }

  if (backdrop && !backdrop.dataset.bound) {
      backdrop.dataset.bound = 'true';
      backdrop.addEventListener('click', closeDrawer);
  }

  if (!window._drawerEscapeBound) {
      window._drawerEscapeBound = true;
      document.addEventListener('keydown', (e) => {
          if (e.key === 'Escape' && drawer?.classList.contains('show')) {
              closeDrawer();
          }
      });
  }

  drawer?.querySelectorAll('.drawer-link').forEach(link => {
      if (!link.dataset.bound) {
          link.dataset.bound = 'true';
          link.addEventListener('click', () => {
              closeDrawer();
          });
      }
  });

  if (typeof window.initLiveSearch === 'function') {
      window.initLiveSearch();
  }

  updateCartCount();
}

function showAddedToCartAlert(productName) {
  let notification = document.getElementById('cart-notification');
  if (!notification) {
    notification = document.createElement('div');
    notification.id = 'cart-notification';
    notification.className = 'notification';
    document.body.appendChild(notification);
  }
  notification.innerHTML = `<i class="fas fa-check-circle me-1" style="color:#34D399;"></i> <span><strong>${productName}</strong> added to cart!</span>`;
  notification.classList.add('show');
  if (navigator.vibrate) {
    try { navigator.vibrate(30); } catch(e) {}
  }
  setTimeout(() => {
    notification.classList.remove('show');
  }, 2200);
}

// Automatically bind to DOM load
document.addEventListener('DOMContentLoaded', () => {
    initMobileExperience();
    ensureCatalogAndReconcileCart();
    updateCartCount();
    updateProductButtons();
});

// Reconcile prices dynamically when live database products are synced
document.addEventListener('productsSynced', () => {
    ensureCatalogAndReconcileCart();
});

// Re-evaluate on resize/orientation change
window.addEventListener('resize', () => {
    updateCartCount();
});

// Global modal backdrop lockup prevention:
// Ensures that after any modal action or navigation, stale backdrops never freeze the user interface
document.addEventListener('hidden.bs.modal', function () {
    document.querySelectorAll('.modal-backdrop').forEach(el => el.remove());
    document.body.classList.remove('modal-open');
    document.body.style.removeProperty('overflow');
    document.body.style.removeProperty('padding-right');
});
