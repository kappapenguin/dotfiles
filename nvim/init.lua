------------------
--   LazyVim    --
------------------
-- load lazyvim
require("config.lazy")

---------------
--  Function --
---------------
-- mark cursor before scrolling
local last_scroll_time = 0
local function mark_scroll(cmd)
  local keys = vim.api.nvim_replace_termcodes(cmd, true, false, true)
  return function()
    local now = (vim.uv or vim.loop).now()
    if vim.api.nvim_get_mode().mode == "n" then
      if now - last_scroll_time > 700 then
        vim.cmd("normal! m'")
      end
      last_scroll_time = now
      vim.cmd("normal! " .. keys)
    else
      last_scroll_time = now
      vim.api.nvim_feedkeys(keys, "n", false)
    end
  end
end

-- count characters
vim.api.nvim_create_user_command("CharCount", function(opts)
  local lines
  if opts.range > 0 then
    local mode = vim.fn.visualmode()
    local start_pos, end_pos = vim.fn.getpos("'<"), vim.fn.getpos("'>")
    local from_visual = vim.fn.histget(":", -1):match("^'<,'>") ~= nil
    if from_visual and mode ~= "" and start_pos[2] == opts.line1 and end_pos[2] == opts.line2 then
      lines = vim.fn.getregion(start_pos, end_pos, { type = mode })
    else
      lines = vim.api.nvim_buf_get_lines(0, opts.line1 - 1, opts.line2, false)
    end
  else
    lines = vim.api.nvim_buf_get_lines(0, 0, -1, false)
  end

  vim.notify(vim.fn.strchars(table.concat(lines, "")) .. " chars")
end, { range = true })

---------------
--  Options  --
---------------
if (vim.env.SSH_CONNECTION or "") == "" and (vim.env.SSH_TTY or "") == "" then
  vim.opt.clipboard = "unnamedplus"
end
vim.opt.spell = false
vim.opt.wrap = true
vim.opt.breakindent = true

local function options(expandtab)
  -- use space indent in default
  if expandtab == nil then
    expandtab = true
  end

  vim.opt_local.formatoptions:remove({ "c", "r", "o" })
  vim.opt_local.spell = false
  vim.opt_local.wrap = true
  vim.opt_local.breakindent = true

  -- format
  vim.opt_local.smartindent = true
  vim.opt_local.tabstop = 2
  vim.opt_local.shiftwidth = 2
  vim.opt_local.expandtab = expandtab
end

-- apply options
options()
--   space indent
local opt_group = vim.api.nvim_create_augroup("user_options", { clear = true })
vim.api.nvim_create_autocmd("FileType", {
  group = opt_group,
  pattern = "*",
  callback = function()
    options()
  end,
})
--   tab indent
vim.api.nvim_create_autocmd("FileType", {
  group = opt_group,
  pattern = { "gdscript", "make", "go", "gitconfig" },
  callback = function()
    options(false)
  end,
})
--   disable LazyVim's wrap_spell autocmd so spell stays off on text/markdown
vim.api.nvim_create_autocmd("User", {
  group = opt_group,
  pattern = "VeryLazy",
  callback = function()
    pcall(vim.api.nvim_del_augroup_by_name, "lazyvim_wrap_spell")
  end,
})

---------------
--  Keymaps  --
---------------
local opts = { noremap = true, silent = true }

-- insert
vim.keymap.set("i", "jj", "<Esc>", opts)
vim.keymap.set("i", "<C-l>", "<Del>", opts)
vim.keymap.set("i", "<C-k>", "<C-o>O", opts)

-- viewing (LazyVim handles j/k display-line motion on VeryLazy)
vim.keymap.set({ "n", "v" }, "<C-u>", "5k", opts)
vim.keymap.set({ "n", "v" }, "<C-d>", "5j", opts)
vim.keymap.set({ "n", "v" }, "P", "gP", opts)
vim.keymap.set({ "n", "v" }, "<ScrollWheelDown>", mark_scroll("3<C-e>"), opts)
vim.keymap.set({ "n", "v" }, "<ScrollWheelUp>", mark_scroll("3<C-y>"), opts)

-- notify completion
vim.notify("initialization completed")
