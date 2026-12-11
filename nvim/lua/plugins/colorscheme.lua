return {
  {
    "folke/tokyonight.nvim",
    opts = {
      on_highlights = function(hl, c)
        hl.DiagnosticUnnecessary = { fg = c.fg }
        hl["@lsp.tag.unnecessary"] = { fg = c.fg }
        hl["@lsp.mod.unresolvedReference"] = {}
        hl["@lsp.type.unresolvedReference"] = {}
      end,
    },
  },
}
