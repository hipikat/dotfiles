-- Plugins
-- Bootstrap lazy.nvim
local lazypath = vim.fn.stdpath("data") .. "/lazy/lazy.nvim"
if not (vim.uv or vim.loop).fs_stat(lazypath) then
  local lazyrepo = "https://github.com/folke/lazy.nvim.git"
  local out = vim.fn.system({ "git", "clone", "--filter=blob:none", "--branch=stable", lazyrepo, lazypath })
  if vim.v.shell_error ~= 0 then
    vim.api.nvim_echo({
      { "Failed to clone lazy.nvim:\n", "ErrorMsg" },
      { out, "WarningMsg" },
      { "\nPress any key to exit..." },
    }, true, {})
    vim.fn.getchar()
    os.exit(1)
  end
end
vim.opt.rtp:prepend(lazypath)

-- Make sure to setup `mapleader` and `maplocalleader` before
-- loading lazy.nvim so that mappings are correct.
-- This is also a good place to setup other settings (vim.opt)
vim.g.mapleader = " "
vim.g.maplocalleader = "\\"

-- Setup lazy.nvim
require("lazy").setup({
  spec = {
    "neovim/nvim-lspconfig",
    { "williamboman/mason.nvim", opts = {} },
    {
      "williamboman/mason-lspconfig.nvim",
      opts = { ensure_installed = { "harper_ls" } },
    },
  },
  -- Configure any other settings here. See the documentation for more details.
  -- colorscheme that will be used when installing plugins.
  install = { colorscheme = { "habamax" } },
  -- automatically check for plugin updates
  checker = { enabled = true },
})

-- Harper: spell/grammar checker LSP (binary fetched by mason.nvim from GitHub releases)
vim.lsp.config("harper_ls", {
  settings = {
    ["harper-ls"] = {
      dialect = "Australian",
    },
  },
})
vim.lsp.enable("harper_ls")


-- Clear background for various UI elements
local clear_bg = function()
  vim.api.nvim_set_hl(0, "Normal", { bg = "NONE", ctermbg = "NONE" })
  vim.api.nvim_set_hl(0, "NormalNC", { bg = "NONE", ctermbg = "NONE" })
  vim.api.nvim_set_hl(0, "SignColumn", { bg = "NONE", ctermbg = "NONE" })
  vim.api.nvim_set_hl(0, "StatusLine", { bg = "NONE", ctermbg = "NONE" })
  vim.api.nvim_set_hl(0, "NeoTreeNormal", { bg = "NONE", ctermbg = "NONE" })
  vim.api.nvim_set_hl(0, "NvimTreeNormal", { bg = "NONE", ctermbg = "NONE" })
end

-- Run it on startup and whenever a colorscheme loads
clear_bg()
vim.api.nvim_create_autocmd("ColorScheme", { callback = clear_bg })


--------
-- Set default options
vim.opt.autoindent = true -- Auto-indenting
vim.opt.hlsearch = false  -- No highlighting search matches
vim.opt.number = true     -- Enable line numbers
vim.opt.ic = true         -- Ignore case in search patterns
vim.opt.incsearch = true  -- Incremental search
vim.opt.wrap = false      -- No wrapping of lines
vim.o.mouse = 'a'         -- Enable mouse support in all modes
vim.wo.scrolloff = 3      -- Display context around the cursor line

vim.opt.expandtab = true  -- Convert tabs to spaces
vim.opt.shiftwidth = 4    -- Number of spaces to use for each step of (auto)indent
vim.opt.softtabstop = 0   -- Number of spaces that a <Tab> counts for while editing
vim.opt.tabstop = 4       -- Number of spaces that a <Tab> in the file counts for
vim.opt.smarttab = false  -- Disable smarttab to prevent smart behavior

vim.cmd([[
  autocmd FileType yaml setlocal shiftwidth=2 softtabstop=2 tabstop=2
]])

-- Check for external edits when regaining focus, switching buffers, or pausing
-- in Normal or Insert mode. 'autoread' reloads buffers with no unsaved changes.
vim.api.nvim_create_autocmd({ "FocusGained", "BufEnter", "CursorHold", "CursorHoldI" }, {
  group = vim.api.nvim_create_augroup("CheckExternalChanges", { clear = true }),
  command = "checktime",
})

-- Clipboard options

-- Use the unnamed register for all yank, delete, change and put operations which would normally go to the clipboard.
-- vim.opt.clipboard = "unnamed"

-- Use the + and * registers for all yank, delete, change and put operations which would normally go to the clipboard.
vim.opt.clipboard = "unnamedplus"

-- Use both the unnamed and the + and * registers for all yank, delete, change and put operations which would normally go to the clipboard.
-- vim.opt.clipboard = "unnamed,unnamedplus"

-- GUI font settings (VimR manages its own font)
if vim.fn.exists('g:gui_vimr') == 0 then
  vim.opt.guifont = 'Fira Code:h13, Menlo:h13, Monospace:h13'
end

-- Visual bell instead of an auditory bell
vim.opt.visualbell = true

-- Load the colorscheme
vim.cmd('colorscheme softwake-dark')  -- Set preferred color scheme

-- Enable syntax highlighting
vim.cmd('syntax enable')

-- Set leader key to comma
vim.g.mapleader = ","

-- Always set cursor to a thin line in insert mode
vim.g.vscode = {}
vim.g.vscode.cursorStylePerMode = 1

-- Toggle commands
vim.api.nvim_set_keymap('n', '<leader>#', ':set number!<CR>', { noremap = true, silent = true })
--vim.api.nvim_set_keymap('n', '<leader>v', ':set paste!<CR>', { noremap = true, silent = true })
vim.api.nvim_set_keymap('n', '<leader>w', ':set nolist!<CR>', { noremap = true, silent = true })
vim.api.nvim_set_keymap('n', '<leader>s', ':set spell!<CR>', { noremap = true, silent = true })
vim.api.nvim_set_keymap('n', '<leader>r', ':set wrap!<CR>:set linebreak!<CR>', { noremap = true, silent = true })
vim.api.nvim_set_keymap('n', '<leader>,', ':set hlsearch!<CR>', { noremap = true, silent = true })
vim.api.nvim_set_keymap('n', '<leader>l', ':set syntax=', {noremap = true, silent = false})

-- Show diagnostics for the current line (comma, then d)
vim.keymap.set('n', '<leader>d', vim.diagnostic.open_float, { desc = 'Show line diagnostics' })

-- Function to toggle paste mode and restore tab settings
function TogglePasteMode()
    vim.g.original_expandtab = vim.o.expandtab
    vim.g.original_tabstop = vim.o.tabstop
    vim.g.original_shiftwidth = vim.o.shiftwidth
    vim.g.original_softtabstop = vim.o.softtabstop

    vim.cmd('set paste!')

    vim.opt.expandtab = vim.g.original_expandtab
    vim.opt.tabstop = vim.g.original_tabstop
    vim.opt.shiftwidth = vim.g.original_shiftwidth
    vim.opt.softtabstop = vim.g.original_softtabstop
    vim.opt.smarttab = false -- Disable smarttab to prevent smart behavior

    if vim.g.paste_mode_enabled then
        print("Paste-mode enabled")
    else
        print("Paste-mode disabled")
    end
end

-- Initialize paste mode status
vim.g.paste_mode_enabled = false

-- Set keymap to toggle paste mode and restore tab settings
vim.api.nvim_set_keymap('n', '<leader>v', ':lua TogglePasteMode()<CR>', { noremap = true, silent = true })

-- Map F-keys to tabs for normal and insert modes
local function set_tab_keymap(key, tab_number)
    local command = '<Esc>' .. tab_number .. 'gt'
    vim.api.nvim_set_keymap('n', key, tab_number .. 'gt', {noremap = true, silent = true})
    vim.api.nvim_set_keymap('i', key, command, {noremap = true, silent = true})
end

for i = 1, 10 do
    set_tab_keymap('<F'..i..'>', tostring(i))
end

-- Restructured Text Headline Mappings
for i, char in ipairs({'#', '*', '=', '-', '^'}) do
    vim.api.nvim_set_keymap('n', '<leader>'..i, 'yyPVr'..char..'yyjp', { noremap = true, silent = true })
end

-- Move to the next/previous tab with standard Mac keybindings
if vim.fn.exists('g:gui_vimr') == 1 then
    local modes = { 'n', 'i', 'x' }
    vim.keymap.set(modes, '<D-S-{>', '<Cmd>tabprevious<CR>')
    vim.keymap.set(modes, '<D-S-}>', '<Cmd>tabnext<CR>')
end
