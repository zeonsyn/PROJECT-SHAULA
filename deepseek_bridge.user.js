// ==UserScript==
// @name         Companion OS - DeepSeek Web-Chat Bridge
// @namespace    http://127.0.0.1:8080/
// @version      1.0.0
// @description  Relays prompts from Companion OS (app_host.py) to an open chat.deepseek.com tab.
// @match        https://chat.deepseek.com/*
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// ==/UserScript==

(function () {
    'use strict';
    const BASE = 'http://127.0.0.1:8080/api/bridge/deepseek';
    let busy = false;

    function apiPost(endpoint, payload) {
        return new Promise((resolve, reject) => {
            GM_xmlhttpRequest({
                method: 'POST',
                url: `${BASE}/${endpoint}`,
                headers: { 'Content-Type': 'application/json' },
                data: JSON.stringify(payload || {}),
                onload: (r) => {
                    try { resolve(JSON.parse(r.responseText)); }
                    catch (e) { resolve({}); }
                },
                onerror: reject,
            });
        });
    }

    async function handleTask(task) {
        busy = true;
        try {
            const ta = document.querySelector('textarea');
            if (!ta) throw new Error('DeepSeek textarea not found');
            const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
            setter.call(ta, task.prompt);
            ta.dispatchEvent(new Event('input', { bubbles: true }));
            await new Promise(r => setTimeout(r, 200));
            const sendBtn = document.querySelector('[role="button"][aria-label*="Send"], button[type="submit"]');
            if (sendBtn) sendBtn.click();
            else ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));

            // Wait for response to settle
            let lastText = '';
            let stable = 0;
            for (let i = 0; i < 60; i++) {
                await new Promise(r => setTimeout(r, 600));
                const msgs = document.querySelectorAll('.ds-markdown, [class*="markdown"]');
                const cur = msgs.length ? msgs[msgs.length - 1].innerText.trim() : '';
                if (cur && cur === lastText) {
                    stable++;
                    if (stable >= 3) break;
                } else {
                    lastText = cur;
                    stable = 0;
                }
            }
            await apiPost('result', { id: task.id, reply: lastText });
        } catch (err) {
            await apiPost('result', { id: task.id, error: err.message || String(err) });
        } finally {
            busy = false;
        }
    }

    setInterval(async () => {
        if (busy) return;
        try {
            const data = await apiPost('poll', {});
            if (data.reset) {
                const newChatBtn = Array.from(document.querySelectorAll('button, a, div[role="button"]'))
                    .find(el => /new chat/i.test(el.innerText || ''));
                if (newChatBtn) newChatBtn.click();
            } else if (data.task) {
                await handleTask(data.task);
            }
        } catch (e) {}
    }, 1500);
})();
