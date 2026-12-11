return {
  {
    "neovim/nvim-lspconfig",
    opts = {
      servers = {
        ["*"] = {
          keys = {
            { "<c-k>", false, mode = "i" },
          },
        },
        -- Godot
        gdscript = {
          name = "godot",
          cmd = function(dispatchers)
            return vim.lsp.rpc.connect("127.0.0.1", tonumber(vim.env.GDScript_Port) or 6005)(dispatchers)
          end,
        },
        -- Dioxus Tailwind
        tailwindcss = {
          filetypes_include = { "rust" },
          settings = {
            tailwindCSS = {
              includeLanguages = {
                rust = "html",
              },
              experimental = {
                classRegex = {
                  'class:\\s*"([^"]*)"',
                },
              },
            },
          },
        },
      },
    },
  },
}
