(function () {
  document.querySelectorAll('[data-open-modal]').forEach(function (button) {
    button.addEventListener('click', function () {
      var menu = button.closest('details.loc-detail-menu');
      if (menu) {
        menu.open = false;
      }
      var dialog = document.getElementById(button.getAttribute('data-open-modal'));
      if (dialog && typeof dialog.showModal === 'function') {
        dialog.showModal();
      }
    });
  });

  document.addEventListener('click', function (event) {
    document.querySelectorAll('details.loc-detail-menu[open]').forEach(function (menu) {
      if (!menu.contains(event.target)) {
        menu.open = false;
      }
    });
  });

  document.querySelectorAll('[data-close-modal]').forEach(function (button) {
    button.addEventListener('click', function () {
      var dialog = button.closest('dialog');
      if (dialog) {
        dialog.close();
      }
    });
  });

  (function setupConfirmDialog() {
    var dialog = document.getElementById('confirm-dialog');
    if (!dialog) {
      return;
    }
    var messageEl = dialog.querySelector('[data-confirm-message]');
    var titleEl = dialog.querySelector('#confirm-dialog-title');
    var acceptBtn = dialog.querySelector('[data-confirm-accept]');
    var pendingForm = null;

    document.querySelectorAll('form[data-confirm]').forEach(function (form) {
      form.addEventListener('submit', function (event) {
        if (form.getAttribute('data-confirmed') === '1') {
          form.removeAttribute('data-confirmed');
          return;
        }
        event.preventDefault();
        pendingForm = form;
        if (titleEl) {
          titleEl.textContent = form.getAttribute('data-confirm-title') || 'Potvrda';
        }
        if (messageEl) {
          messageEl.textContent = form.getAttribute('data-confirm') || 'Da li ste sigurni?';
        }
        if (acceptBtn) {
          acceptBtn.textContent = form.getAttribute('data-confirm-action') || 'Obriši';
        }
        if (typeof dialog.showModal === 'function') {
          dialog.showModal();
        }
      });
    });

    if (acceptBtn) {
      acceptBtn.addEventListener('click', function () {
        if (!pendingForm) {
          dialog.close();
          return;
        }
        var form = pendingForm;
        pendingForm = null;
        form.setAttribute('data-confirmed', '1');
        dialog.close();
        if (typeof form.requestSubmit === 'function') {
          form.requestSubmit();
        } else {
          form.submit();
        }
      });
    }

    dialog.addEventListener('close', function () {
      pendingForm = null;
    });
  })();

  (function setupModalScrollLock() {
    var locked = 0;
    var previousOverflow = '';
    var previousPadding = '';
    var SHEET_MS = 320;

    function lockBody() {
      if (locked === 0) {
        var gutter = Math.max(0, window.innerWidth - document.documentElement.clientWidth);
        previousOverflow = document.documentElement.style.overflow;
        previousPadding = document.body.style.paddingRight;
        document.documentElement.style.overflow = 'hidden';
        document.body.style.overflow = 'hidden';
        if (gutter > 0) {
          document.body.style.paddingRight = gutter + 'px';
        }
      }
      locked += 1;
    }

    function unlockBody() {
      locked = Math.max(0, locked - 1);
      if (locked === 0) {
        document.documentElement.style.overflow = previousOverflow;
        document.body.style.overflow = '';
        document.body.style.paddingRight = previousPadding;
      }
    }

    function isSheetModal(dialog) {
      return !!(dialog && dialog.classList.contains('sheet-modal'));
    }

    function syncSheetViewport(dialog) {
      if (!isSheetModal(dialog)) {
        return;
      }
      var vv = window.visualViewport;
      if (!vv) {
        return;
      }
      var maxH = Math.max(220, Math.floor(vv.height * 0.92));
      dialog.style.maxHeight = maxH + 'px';
      var card = dialog.querySelector('.sheet-modal-card');
      if (card) {
        card.style.maxHeight = maxH + 'px';
      }
    }

    function clearSheetViewport(dialog) {
      if (!isSheetModal(dialog)) {
        return;
      }
      dialog.style.maxHeight = '';
      var card = dialog.querySelector('.sheet-modal-card');
      if (card) {
        card.style.maxHeight = '';
      }
    }

    function onViewportChange() {
      document.querySelectorAll('dialog.sheet-modal[open]').forEach(syncSheetViewport);
    }

    function afterSheetOpen(dialog) {
      lockBody();
      syncSheetViewport(dialog);
      var firstField = dialog.querySelector('input, select, textarea');
      if (firstField && window.matchMedia('(min-width: 720px)').matches) {
        firstField.focus();
      }
    }

    document.querySelectorAll('dialog.modal').forEach(function (dialog) {
      dialog.addEventListener('close', function () {
        unlockBody();
        clearSheetViewport(dialog);
      });
    });

    var nativeShowModal = HTMLDialogElement.prototype.showModal;
    HTMLDialogElement.prototype.showModal = function () {
      var wasOpen = this.open;
      nativeShowModal.call(this);
      if (!wasOpen && this.open) {
        var dialog = this;
        if (isSheetModal(dialog)) {
          // Ne diraj layout / fokus dok sheet animira — to kvari glatkoću.
          window.setTimeout(function () {
            if (dialog.open) {
              afterSheetOpen(dialog);
            }
          }, SHEET_MS);
        } else {
          lockBody();
        }
      }
    };

    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', onViewportChange);
      window.visualViewport.addEventListener('scroll', onViewportChange);
    }
  })();

  document.querySelectorAll('dialog.modal[data-open]').forEach(function (dialog) {
    if (typeof dialog.showModal === 'function' && !dialog.open) {
      dialog.showModal();
    }
  });

  window.setTimeout(function () {
    document.querySelectorAll('#toasts .toast').forEach(function (toast) {
      toast.classList.add('is-out');
      window.setTimeout(function () {
        toast.remove();
      }, 220);
    });
  }, 3000);

  document.querySelectorAll('[data-password-toggle]').forEach(function (button) {
    button.addEventListener('click', function () {
      var wrap = button.closest('.password-input');
      var input = wrap && wrap.querySelector('input');
      if (!input) {
        return;
      }
      var show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      button.setAttribute('aria-pressed', show ? 'true' : 'false');
      button.setAttribute('aria-label', show ? 'Sakrij lozinku' : 'Prikaži lozinku');
    });
  });

  document.querySelectorAll('[data-room-filter]').forEach(function (form) {
    var select = form.querySelector('[data-room-select]');
    if (!select) {
      return;
    }
    select.addEventListener('change', function () {
      form.submit();
    });

    if (!form.hasAttribute('data-searchable')) {
      return;
    }

    var combo = form.querySelector('[data-room-combo]');
    var trigger = form.querySelector('[data-room-combo-trigger]');
    var panel = form.querySelector('[data-room-combo-panel]');
    var search = form.querySelector('[data-room-combo-search]');
    var list = form.querySelector('[data-room-combo-list]');
    var empty = form.querySelector('[data-room-combo-empty]');
    var label = form.querySelector('[data-room-combo-label]');
    if (!combo || !trigger || !panel || !search || !list) {
      return;
    }

    form.classList.add('is-combo');
    combo.hidden = false;

    var options = Array.prototype.map.call(select.options, function (opt) {
      return {
        value: opt.value,
        label: (opt.textContent || '').replace(/\s+\(\d+\)\s*$/, '').trim(),
        count: opt.getAttribute('data-count') || '0',
        selected: opt.selected,
      };
    });

    function closePanel() {
      panel.hidden = true;
      trigger.setAttribute('aria-expanded', 'false');
    }

    function openPanel() {
      panel.hidden = false;
      trigger.setAttribute('aria-expanded', 'true');
      search.value = '';
      renderList('');
      window.setTimeout(function () {
        search.focus();
      }, 0);
    }

    function renderList(query) {
      var q = (query || '').trim().toLowerCase();
      list.innerHTML = '';
      var matches = options.filter(function (opt) {
        if (!q) {
          return true;
        }
        return opt.label.toLowerCase().indexOf(q) !== -1;
      });
      if (empty) {
        empty.hidden = matches.length > 0;
      }
      matches.forEach(function (opt, index) {
        var item = document.createElement('li');
        item.setAttribute('role', 'presentation');
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'temps-room-combo-option';
        if (opt.selected) {
          btn.className += ' is-selected';
        }
        if (index === 0) {
          btn.className += ' is-active';
        }
        btn.setAttribute('role', 'option');
        btn.setAttribute('aria-selected', opt.selected ? 'true' : 'false');
        btn.dataset.value = opt.value;
        btn.innerHTML =
          '<span>' + opt.label + '</span>' +
          '<span class="temps-room-combo-option-count">' + opt.count + '</span>';
        btn.addEventListener('click', function () {
          select.value = opt.value;
          if (label) {
            label.textContent = opt.label + ' (' + opt.count + ')';
          }
          closePanel();
          form.submit();
        });
        item.appendChild(btn);
        list.appendChild(item);
      });
    }

    trigger.addEventListener('click', function () {
      if (panel.hidden) {
        openPanel();
      } else {
        closePanel();
      }
    });

    search.addEventListener('input', function () {
      renderList(search.value);
    });

    document.addEventListener('click', function (event) {
      if (!form.contains(event.target)) {
        closePanel();
      }
    });

    form.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') {
        closePanel();
        trigger.focus();
      }
    });
  });
})();
