"""Centralized semantic Threads selectors with fallbacks."""

LOGIN_SELECTORS = (
    'input[name="username"]',
    'input[autocomplete="username"]',
    'input[type="password"]',
    'form[action*="login" i]',
    'a[href*="/login" i]',
)

AUTHENTICATED_SELECTORS = (
    'a[href="/activity"]',
    'a:has([aria-label*="Activity" i])',
    'a:has([aria-label*="Hoạt động" i])',
    'a:has([aria-label*="Create" i])',
    'a:has([aria-label*="Tạo" i])',
    'a:has([aria-label*="Profile" i])',
    'a:has([aria-label*="Trang cá nhân" i])',
)

ACCOUNT_PROFILE_LINK_SELECTORS = (
    'a:has([aria-label*="Profile" i])',
    'a:has([aria-label*="Trang cá nhân" i])',
    'a[aria-label*="Profile" i][href*="/@"]',
    'a[aria-label*="Trang cá nhân" i][href*="/@"]',
)

REPLY_BUTTON_SELECTORS = (
    'button[aria-label*="Reply" i]',
    '[role="button"][aria-label*="Reply" i]',
    'button[aria-label*="Trả lời" i]',
    '[role="button"][aria-label*="Trả lời" i]',
)

REPLY_EDITOR_SELECTORS = (
    '[role="dialog"] [contenteditable="true"][role="textbox"]',
    '[role="dialog"] textarea',
    '[contenteditable="true"][role="textbox"]',
)

SUBMIT_REPLY_SELECTORS = (
    '[role="dialog"] button:has-text("Post")',
    '[role="dialog"] button:has-text("Đăng")',
    '[role="dialog"] [role="button"]:has-text("Reply")',
    '[role="dialog"] [role="button"]:has-text("Trả lời")',
)

MORE_MENU_SELECTORS = (
    'button[aria-label*="More" i]',
    '[role="button"][aria-label*="More" i]',
    'button[aria-label*="Xem thêm" i]',
    '[role="button"][aria-label*="Xem thêm" i]',
)

HIDE_REPLY_SELECTORS = (
    '[role="menuitem"]:has-text("Hide")',
    '[role="menuitem"]:has-text("Ẩn")',
    '[role="button"]:has-text("Hide")',
    '[role="button"]:has-text("Ẩn")',
)

EXTRACT_CANDIDATES_JS = r"""
() => {
  const absolute = href => { try { return new URL(href, location.origin).href; } catch { return ""; } };
  const output = [], seen = new Set();
  for (const link of document.querySelectorAll('a[href*="/post/"]')) {
    const postUrl = absolute(link.getAttribute("href") || "");
    if (!postUrl || seen.has(postUrl)) continue;
    seen.add(postUrl);
    let card = link.closest('article, [role="article"]');
    if (!card) {
      let current = link;
      for (let depth = 0; depth < 8 && current?.parentElement; depth += 1) {
        current = current.parentElement;
        const length = (current.innerText || "").trim().length;
        if (length >= 20 && length <= 6000) card = current;
      }
    }
    if (!card) continue;
    const match = postUrl.match(/\/@([^/]+)\/post\/([^/?#]+)/);
    const blocks = [...card.querySelectorAll('[dir="auto"]')]
      .map(node => (node.innerText || "").trim())
      .filter(text => text && text.length <= 3000 && !/^(like|reply|repost|share|follow|thích|trả lời|đăng lại|chia sẻ)$/i.test(text));
    const text = blocks.sort((a, b) => b.length - a.length)[0] || "";
    if (!text) continue;
    const externalDomains = [...card.querySelectorAll('a[href^="http"]')].map(a => {
      try { const host = new URL(a.href).hostname.toLowerCase(); return host.endsWith('threads.com') || host.endsWith('threads.net') ? "" : host; } catch { return ""; }
    }).filter(Boolean);
    output.push({
      post_url: postUrl,
      post_id: match ? match[2] : "",
      author_username: match ? decodeURIComponent(match[1]) : "",
      text,
      timestamp: card.querySelector("time")?.getAttribute("datetime") || "",
      context_chain: [...card.querySelectorAll('[dir="auto"]')].map(n => ({text: (n.innerText || "").trim()})).filter(x => x.text).slice(0, 8),
      external_domains: [...new Set(externalDomains)],
      parent_author_username: "",
      is_top_level_reply: false
    });
  }
  return output;
}
"""
