return {
  {
    "stevearc/conform.nvim",
    opts = function(_, opts)
      local dioxus_cache = {}
      local uv = vim.uv or vim.loop
      local home_stop = uv and uv.os_homedir and vim.fs.normalize(uv.os_homedir()) or nil

      local dioxus_cache_group = vim.api.nvim_create_augroup("dotfiles_dioxus_cache", { clear = true })
      vim.api.nvim_create_autocmd("BufWritePost", {
        group = dioxus_cache_group,
        pattern = "Dioxus.toml",
        callback = function(ev)
          if vim.fs.basename(ev.file) == "Dioxus.toml" then
            dioxus_cache = {}
          end
        end,
      })
      vim.api.nvim_create_autocmd("DirChanged", {
        group = dioxus_cache_group,
        pattern = "*",
        callback = function()
          dioxus_cache = {}
        end,
      })

      local function is_dioxus_project(_, ctx)
        local dir = ctx.dirname
        if dir and dioxus_cache[dir] ~= nil then
          return dioxus_cache[dir]
        end
        local found = vim.fs.find("Dioxus.toml", {
          upward = true,
          path = ctx.filename,
          stop = home_stop,
        })[1] ~= nil
        if dir then
          dioxus_cache[dir] = found
        end
        return found
      end

      opts.formatters_by_ft = opts.formatters_by_ft or {}
      opts.formatters_by_ft.gdscript = { "gdformat" }
      opts.formatters_by_ft.rust = { "rustfmt", "dioxus", "rustywind" }
      opts.formatters = opts.formatters or {}
      opts.formatters.dioxus = {
        condition = is_dioxus_project,
      }
      opts.formatters.rustywind = {
        prepend_args = { "--custom-regex", [[class:\s*\x22([^\x22]*)\x22]] },
        condition = is_dioxus_project,
      }
      return opts
    end,
  },
}
