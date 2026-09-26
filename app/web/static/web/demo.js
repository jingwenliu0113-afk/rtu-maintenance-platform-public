/*
 * 共用的一點點 JavaScript（docs/06 第 2 節：Jinja2＋Bootstrap＋少量 JavaScript）
 *
 * 1. Demo 帳號切換：只能選預先建立的帳號；登入的人由伺服器的 session 記住，不靠前端變數假裝權限。
 * 2. class="api-form" 的表單：按下送出時，改成呼叫 data-url 的 API（送 JSON），並帶上 data-key 當 Idempotency-Key。
 *    成功 → 顯示「誰、做了什麼、成功」，重新整理頁面；失敗 → 顯示伺服器回的錯誤訊息，頁面不動。
 *    能不能做、狀態對不對，一律由伺服器檢查；這裡只負責把表單送出去。
 *
 * api-form 的寫法（完整說明在 app/web/README.md）：
 *   <form class="api-form" data-method="POST" data-url="/api/v1/..." data-key="{{ new_key() }}" data-label="核准"
 *         data-next="?work_order_id=...">                                           → 成功後改到這一頁（沒寫就重新整理）
 *     <input type="hidden" name="expected_version" value="3" data-type="int">    → 數字
 *     <textarea name="note"></textarea>                                             → 文字
 *     <textarea name="completion.attachments" data-type="lines"></textarea>         → 一行一個，變成清單
 *     <input name="title" value="原本的標題" data-only-if-changed>                  → 有改才送
 *     <fieldset data-checklist="completion.checklist_results">                      → [{"item": 項目, "passed": 有沒有勾}]
 *       <input type="checkbox" data-item="檢查項目">
 *     </fieldset>
 *   </form>
 *   name 裡的「.」代表放進下一層：completion.work_summary → {"completion": {"work_summary": ...}}
 */
(() => {
  'use strict';

  const FLASH_KEY = 'rtu-demo-flash';
  const flashBox = document.getElementById('flash');

  function showFlash(ok, text) {
    if (!flashBox) return;
    const alert = document.createElement('div');
    alert.className = `alert ${ok ? 'alert-success' : 'alert-danger'}`;
    alert.setAttribute('role', 'alert');
    alert.textContent = text;
    flashBox.replaceChildren(alert);
  }

  // 重新整理之後才顯示的訊息；瀏覽器不讓存（例如無痕模式）就不顯示，不影響操作
  function flashAfterReload(ok, text) {
    try {
      sessionStorage.setItem(FLASH_KEY, JSON.stringify({ ok, text }));
    } catch {
      /* 存不了就算了 */
    }
  }

  try {
    const saved = sessionStorage.getItem(FLASH_KEY);
    if (saved) {
      sessionStorage.removeItem(FLASH_KEY);
      const { ok, text } = JSON.parse(saved);
      showFlash(ok, text);
    }
  } catch {
    /* 讀不到就算了 */
  }

  async function callApi(method, url, body, idempotencyKey) {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;
    const response = await fetch(url, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'same-origin',
    });
    let json = null;
    try {
      json = await response.json();
    } catch {
      /* 回的不是 JSON */
    }
    return { ok: response.ok, status: response.status, json };
  }

  function errorText(result) {
    const error = result.json && result.json.error;
    return error ? `${error.message}（${error.code}）` : `伺服器回應 ${result.status}`;
  }

  // ---------- 1. Demo 帳號切換 ----------

  const accountForm = document.getElementById('demo-account-form');
  if (accountForm) {
    accountForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      try {
        const result = await callApi('POST', '/api/v1/demo/session', { account_id: accountForm.elements.account_id.value });
        if (result.ok) {
          flashAfterReload(true, `已切換成 ${result.json.data.display_name}`);
          window.location.reload();
          return;
        }
        showFlash(false, `切換帳號沒有成功：${errorText(result)}`);
      } catch {
        showFlash(false, '切換帳號沒有成功：連不上伺服器，請稍後再試');
      }
    });
  }

  const logoutButton = document.getElementById('demo-logout');
  if (logoutButton) {
    logoutButton.addEventListener('click', async () => {
      try {
        await callApi('DELETE', '/api/v1/demo/session');
        flashAfterReload(true, '已登出');
        window.location.reload();
      } catch {
        showFlash(false, '登出沒有成功：連不上伺服器，請稍後再試');
      }
    });
  }

  // ---------- 2. api-form ----------

  function setPath(target, path, value) {
    const parts = path.split('.');
    let node = target;
    for (const part of parts.slice(0, -1)) {
      node[part] = node[part] || {};
      node = node[part];
    }
    node[parts[parts.length - 1]] = value;
  }

  function initialValue(field) {
    if (field.tagName === 'SELECT') {
      const option = Array.from(field.options).find((item) => item.defaultSelected);
      return option ? option.value : '';
    }
    return field.defaultValue;
  }

  function formBody(form) {
    const body = {};
    for (const field of form.querySelectorAll('input[name], textarea[name], select[name]')) {
      if (field.type === 'checkbox') continue;
      if ('onlyIfChanged' in field.dataset && field.value === initialValue(field)) continue;
      let value = field.value;
      if (field.dataset.type === 'int') value = Number.parseInt(value, 10);
      if (field.dataset.type === 'lines') value = value.split('\n').map((line) => line.trim()).filter(Boolean);
      setPath(body, field.name, value);
    }
    for (const group of form.querySelectorAll('fieldset[data-checklist]')) {
      const items = Array.from(group.querySelectorAll('input[type="checkbox"]'))
        .map((box) => ({ item: box.dataset.item, passed: box.checked }));
      setPath(body, group.dataset.checklist, items);
    }
    return body;
  }

  for (const form of document.querySelectorAll('form.api-form')) {
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const button = form.querySelector('[type="submit"]');
      // 送出中先停用按鈕，避免連點；就算真的送了兩次，同一個 Idempotency-Key 伺服器也只做一次
      if (button) button.disabled = true;
      const who = document.body.dataset.actorName || '（沒有登入）';
      const label = form.dataset.label || '操作';
      try {
        const result = await callApi(form.dataset.method || 'POST', form.dataset.url, formBody(form), form.dataset.key);
        if (result.ok) {
          const data = (result.json && result.json.data) || {};
          const version = data.version ? `，工單現在是第 ${data.version} 版` : '';
          flashAfterReload(true, `✔ ${who}：${label}成功${version}`);
          if (form.dataset.next) window.location.assign(form.dataset.next);
          else window.location.reload();
          return;
        }
        showFlash(false, `✖ ${who}：${label}沒有成功——${errorText(result)}`);
      } catch {
        showFlash(false, `✖ ${who}：${label}沒有成功——連不上伺服器，請稍後再試（再按一次不會重複做）`);
      }
      if (button) button.disabled = false;
    });
  }
})();
