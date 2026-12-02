/* Proxmox Monitor — немного JS: скрыть всплывающие сообщения и сворачивать папки. */
(function () {
    'use strict';

    function init() {
        // Скрываем только всплывающие сообщения после действий, а не замечания на странице.
        document.querySelectorAll('.flash-messages .flash').forEach(function (el) {
            setTimeout(function () {
                el.style.transition = 'opacity 300ms ease';
                el.style.opacity = '0';
                setTimeout(function () { el.remove(); }, 300);
            }, 8000);
        });

        // Подтверждение вместо inline onsubmit (CSP запрещает inline-скрипты).
        document.querySelectorAll('form[data-confirm]').forEach(function (form) {
            form.addEventListener('submit', function (ev) {
                if (!window.confirm(form.getAttribute('data-confirm') || '')) {
                    ev.preventDefault();
                }
            });
        });

        // Меню пользователя закрывается кликом мимо него и клавишей Esc.
        var menu = document.querySelector('.user-menu');
        if (menu) {
            document.addEventListener('click', function (ev) {
                if (menu.open && !menu.contains(ev.target)) { menu.open = false; }
            });
            document.addEventListener('keydown', function (ev) {
                if (ev.key === 'Escape' && menu.open) { menu.open = false; menu.querySelector('summary').focus(); }
            });
        }

        // «Внешние NAS»: SNMPv2c показывает поле community и предупреждение вместо полей v3.
        var v2c = document.getElementById('v2c');
        if (v2c) {
            var syncV2c = function () {
                document.getElementById('v2c-warn').style.display = v2c.checked ? '' : 'none';
                document.getElementById('v3-fields').style.display = v2c.checked ? 'none' : '';
                document.getElementById('v2c-field').style.display = v2c.checked ? '' : 'none';
            };
            v2c.addEventListener('change', syncV2c);
            syncV2c();
        }

        setTopbarVar();
        window.addEventListener('resize', setTopbarVar);
        keepScroll();
        revealActive();

        initTree();
    }

    // Дерево: сворачивание хостов и кластеров. Состояние в localStorage (pm.tree.collapsed,
    // {sel: true|false}); без хранилища дерево работает, просто не помнит выбор.
    var TREE_KEY = 'pm.tree.collapsed';
    var TREE_AUTO_COLLAPSE_GUESTS = 10;

    function loadCollapsed() {
        try {
            var v = JSON.parse(localStorage.getItem(TREE_KEY) || '{}');
            return v && typeof v === 'object' && !Array.isArray(v) ? v : {};
        } catch (e) { return {}; }
    }

    function saveCollapsed(v) {
        try { localStorage.setItem(TREE_KEY, JSON.stringify(v)); } catch (e) { /* без хранилища */ }
    }

    function initTree() {
        var rows = document.querySelectorAll('.tree-list .tree-node');
        if (!rows.length) { return; }
        var bySel = {}, guests = {};
        rows.forEach(function (li) {
            bySel[li.getAttribute('data-sel')] = li;
            var p = li.getAttribute('data-parent');
            if (p && li.getAttribute('data-kind') === 'guest') { guests[p] = (guests[p] || 0) + 1; }
        });
        var stored = loadCollapsed();
        var collapsed = {};
        rows.forEach(function (li) {
            if (!li.querySelector('.tree-toggle')) { return; }
            var sel = li.getAttribute('data-sel');
            collapsed[sel] = sel in stored ? !!stored[sel]
                : (li.getAttribute('data-kind') === 'host' && (guests[sel] || 0) > TREE_AUTO_COLLAPSE_GUESTS);
        });
        // Ветка с выбранным объектом открыта.
        var active = document.querySelector('.tree-list .tree-link.active');
        var cur = active ? active.closest('.tree-node') : null;
        while (cur) {
            var par = cur.getAttribute('data-parent');
            if (par) { collapsed[par] = false; }
            cur = par ? bySel[par] : null;
        }
        function hidden(li) {
            var p = li.getAttribute('data-parent');
            while (p) {
                if (collapsed[p]) { return true; }
                var up = bySel[p];
                p = up ? up.getAttribute('data-parent') : '';
            }
            return false;
        }
        function apply() {
            rows.forEach(function (li) {
                li.classList.toggle('tree-hidden', hidden(li));
                var b = li.querySelector('.tree-toggle');
                if (b) {
                    var open = !collapsed[li.getAttribute('data-sel')];
                    b.setAttribute('aria-expanded', open ? 'true' : 'false');
                    b.textContent = open ? '▾' : '▸';
                }
            });
        }
        rows.forEach(function (li) {
            var b = li.querySelector('.tree-toggle');
            if (!b) { return; }
            b.addEventListener('click', function () {
                var sel = li.getAttribute('data-sel');
                collapsed[sel] = !collapsed[sel];
                stored = loadCollapsed();
                stored[sel] = collapsed[sel];
                saveCollapsed(stored);
                apply();
            });
        });
        apply();
    }

    // Клик по дереву, вкладке карточки или отправка формы в карточке перезагружает
    // страницу. Запоминаем прокрутку окна и дерева и возвращаем её после загрузки,
    // чтобы страница не прыгала наверх. Только своя вкладка браузера, 15 секунд.
    var SCROLL_KEY = 'pm-scroll';

    function saveScroll() {
        var tree = document.querySelector('.tree');
        try {
            sessionStorage.setItem(SCROLL_KEY, JSON.stringify({
                path: location.pathname, t: Date.now(),
                y: window.scrollY, tree: tree ? tree.scrollTop : 0
            }));
        } catch (e) { /* хранилище недоступно — просто без запоминания */ }
    }

    function keepScroll() {
        document.querySelectorAll('.tree-link, .detail-tab, .alert-chip').forEach(function (a) {
            a.addEventListener('click', saveScroll);
        });
        document.querySelectorAll('.detail form').forEach(function (f) {
            f.addEventListener('submit', saveScroll);
        });
        var saved = null;
        try {
            saved = JSON.parse(sessionStorage.getItem(SCROLL_KEY) || 'null');
            sessionStorage.removeItem(SCROLL_KEY);
        } catch (e) { saved = null; }
        if (!saved || saved.path !== location.pathname || Date.now() - saved.t > 15000) {
            return;
        }
        var tree = document.querySelector('.tree');
        if (tree) { tree.scrollTop = saved.tree || 0; }
        // Окно: не дальше начала карточки — справа всегда видна её верхняя часть.
        var ws = document.querySelector('.workspace');
        var top = ws ? Math.max(0, ws.getBoundingClientRect().top + window.scrollY - topbarHeight() - 12) : 0;
        window.scrollTo(0, Math.min(saved.y || 0, top));
    }

    function topbarHeight() {
        var bar = document.querySelector('.topbar');
        return bar ? bar.offsetHeight : 0;
    }

    // Дерево — закреплённая колонка со своей прокруткой (см. .tree в style.css).
    function setTopbarVar() {
        document.documentElement.style.setProperty('--topbar-h', topbarHeight() + 'px');
    }

    function revealActive() {
        var tree = document.querySelector('.tree');
        var active = tree && tree.querySelector('.tree-link.active');
        if (!active) { return; }
        var t = tree.getBoundingClientRect(), a = active.getBoundingClientRect();
        if (a.top < t.top || a.bottom > t.bottom) {
            tree.scrollTop += a.top - t.top - t.height / 3;
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
