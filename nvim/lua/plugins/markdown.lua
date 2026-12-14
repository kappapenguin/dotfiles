local function add_markdownlint_config(table_key)
  return function(_, opts)
    opts[table_key] = opts[table_key] or {}
    opts[table_key]["markdownlint-cli2"] = vim.tbl_deep_extend("force", opts[table_key]["markdownlint-cli2"] or {}, {
      prepend_args = { "--config", vim.fn.stdpath("config") .. "/.markdownlint.json" },
    })
  end
end

return {
  {
    "mfussenegger/nvim-lint",
    optional = true,
    opts = add_markdownlint_config("linters"),
  },
  {
    "stevearc/conform.nvim",
    optional = true,
    opts = add_markdownlint_config("formatters"),
  },
  {
    "MeanderingProgrammer/render-markdown.nvim",
    enabled = false,
  },
}
