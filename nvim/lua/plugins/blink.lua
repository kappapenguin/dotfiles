return {
  "saghen/blink.cmp",
  opts = {
    keymap = {
      preset = "none", -- デフォルト設定をリセット
      ["<C-p>"] = { "select_prev", "fallback" },
      ["<C-n>"] = { "select_next", "fallback" },
      ["<Tab>"] = { "accept", "snippet_forward", "fallback" },
      ["<S-Tab>"] = { "snippet_backward", "fallback" },
      ["<C-space>"] = { "show", "show_documentation", "hide_documentation" },
      ["<C-e>"] = { "cancel", "fallback" }, -- 補完ウィンドウを閉じる
    },
  },
}
