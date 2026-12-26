### PATH
set -gx BUN_INSTALL ~/.bun
ensure_path $BUN_INSTALL/bin
ensure_path ~/.npm-global/bin
ensure_path ~/go/bin
ensure_path ~/.cargo/bin
ensure_path ~/.local/bin
ensure_path ~/.filen-cli/bin
ensure_path /opt/homebrew/bin
ensure_path /opt/homebrew/sbin
ensure_path /opt/homebrew/opt/llvm/bin
ensure_path /opt/homebrew/opt/ccache/libexec
ensure_path /opt/homebrew/opt/ffmpeg-full/bin
ensure_path /opt/homebrew/opt/imagemagick-full/bin
ensure_path /opt/local/bin
ensure_path /opt/local/sbin
ensure_path /usr/games
ensure_path /usr/sbin
ensure_path /usr/local/bin
ensure_path /home/linuxbrew/.linuxbrew/bin
ensure_path ~/.opencode/bin
ensure_path ~/node_modules/.bin

# Nix/Home Manager profiles should win over native package managers.
ensure_path /nix/var/nix/profiles/default/bin
ensure_path ~/.local/state/nix/profile/bin
ensure_path ~/.nix-profile/bin

if status is-interactive
  # Commands to run in interactive sessions can go here
  set -l _platform (uname -s)
  set -l _uid (id -u)
  if not set -q OSTYPE
    switch $_platform
      case Darwin
        set -gx OSTYPE darwin
      case Linux
        set -gx OSTYPE linux
    end
  end

  # Detect SSH even under sudo -i (SSH_TTY/SSH_CONNECTION get cleared by sudo -i)
  # Starship hostname checks SSH_CONNECTION, fish_title checks SSH_TTY.
  # A local shell cannot be sudo -i over SSH, so avoid the process-tree walk there.
  if not set -q SSH_TTY; and set -q SUDO_USER; and pstree -s $fish_pid 2>/dev/null | string match -q '*sshd*'
      set -l _ssh_tty (tty 2>/dev/null)
      if test -n "$_ssh_tty"
          set -gx SSH_TTY $_ssh_tty
          set -gx SSH_CONNECTION "sudo-i"
      end
  end

  ### ALIASES
  # tar
  abbr --add targzip   --position command tar -czvf
  abbr --add targunzip --position command tar -xzvf
  abbr --add untargz   --position command targunzip
  abbr --add targzls   --position command tar -tzvf  # list files

  # docker
  abbr --add d      --position command docker
  abbr --add dexec  --position command docker exec -it
  abbr --add dps    --position command docker ps --format "table {{.ID}}   {{.Status}}     {{.Names}}      {{.Image}}      {{.Ports}}"
  abbr --add dip    --position command docker inspect -f '{{range .NetworkSettings.Networks}}{{println .IPAddress}}{{end}}'
  abbr --add dnls   --position command docker network ls
  abbr --add d-     --position command docker stop
  abbr --add d+     --position command docker start
  abbr --add drm    --position command docker rm
  abbr --add dc     --position command docker compose
  abbr --add dc+    --position command docker compose up
  abbr --add dc-    --position command docker compose down
  abbr --add dprune --position command d system prune -a --volumes

  # micro
  abbr --add m --position command micro

  # find
  abbr --add findne --position command find 2\>/dev/null

  # fd
  abbr --add findd --position command fd --hidden --ignore-case --glob

  # screen
  abbr --add screen+      --position command screen -S
  abbr --add screenc      --position command screen -Rd
  abbr --add screencc     --position command screen -x
  abbr --add screendaemon --position command screen -dmS
  abbr --add screenls     --position command screen -list

  # python
  abbr --add py  --position command python3
  abbr --add pip --position command python3 -m pip
  abbr --add pyvenva --position command source venv/bin/activate
  abbr --add pyvenvd --position command deactivate
  
  # cd
  abbr --add cd.. --position command cd ..
  
  # xattr
  abbr --add attributesread --position command xattr -l

  # downloaders
  abbr --add down --position command axel -a -n
  abbr --add aria16        --position command aria2c -j 16 -x 16
  abbr --add ariaipfsrelay --position command aria2c -j 1 -x 1 --file-allocation=none --allow-overwrite --no-file-allocation=100000M --auto-file-renaming=false
  abbr --add aria16torrent --position command aria2c -j 16 -x 16 --split=16 --enable-dht=true --bt-enable-lpd=true --bt-max-open-files=100
  abbr --add aria16noseed  --position command aria2c -j 16 -x 16 --split=16 --enable-dht=true --bt-enable-lpd=true --bt-max-open-files=100 --seed-time=0

  # disk management
  abbr --add listdisks --position command lsblk -io NAME,TYPE,SIZE,MOUNTPOINT,FSTYPE,MODEL
  abbr --add alldisks --position command listdisks
  abbr --add fm --position command elio
  
  abbr --add freespace    --position command df -kh .
  abbr --add freespaceall --position command df -kh

  abbr --add btr                   --position command btrfs
  abbr --add btrusage              --position command btrfs filesystem usage
  abbr --add btrqgroup             --position command btrfs qgroup show -r
  abbr --add btrusagebysnapshot    --position command btrfs filesystem du -s
  abbr --add btrqgrouprescan       --position command btrfs quota rescan /mnt/btr
  abbr --add btrqgrouprescanstatus --position command btrfs quota rescan -s /mnt/btr
  abbr --add btrremovesnapshot     --position command btrfs subvolume delete --commit-after

  # systemd / launchctl
  if test "$_platform" = Darwin
    abbr --add sc       --position command launchctl
    abbr --add sc+      --position command launchctl load
    abbr --add sc++     --position command launchctl load -w
    abbr --add sc-      --position command launchctl unload
    abbr --add sc--     --position command launchctl unload -w
    abbr --add scr      --position command launchctl kickstart -k
    abbr --add scls     --position command launchctl list
    abbr --add scfailed --position command launchctl blame
  else
    abbr --add sc       --position command systemctl
    abbr --add scdr     --position command systemctl daemon-reload
    abbr --add scrd     --position command systemctl daemon-reload
    abbr --add sc+      --position command systemctl start
    abbr --add sc++     --position command systemctl enable
    abbr --add sc+++    --position command systemctl enable --now
    abbr --add sc-      --position command systemctl stop
    abbr --add sc--     --position command systemctl disable
    abbr --add sc---    --position command systemctl disable --now
    abbr --add scr      --position command systemctl restart
    abbr --add scs      --position command systemctl status -l
    abbr --add scls     --position command systemctl list-units --type=service --state=running
    abbr --add scfailed --position command systemctl list-units --state=failed
  end

  # gnome
  abbr --add gnomedev --position command dbus-run-session -- gnome-shell --devkit
  abbr --add gnomedevlog --position command G_MESSAGES_DEBUG=all MUTTER_DEBUG_DUMMY_MODE_SPECS=1366x768 dbus-run-session -- gnome-shell --devkit \|\& tee /tmp/logs.txt

  # idk im stupid
  abbr --add zshconfig  --position command micro ~/.zshrc
  abbr --add fishconfig --position command micro ~/.config/fish/config.fish
  abbr --add copy --position command cp
  abbr --add move --position command mv
  abbr --add q --position command exit
  abbr --add lll --position command ll -p \| grep -v /
  abbr --add cpr --position command rsync -a --info=progress2
  abbr --add md --position command mkdir -p
  abbr --add rd --position command rmdir
  abbr --add c --position command clear
  # alias mvv in function

  # git
  abbr --add g --position command git
  abbr --add gs --position command git status
  abbr --add gd --position command git diff
  abbr --add gpl --position command git pull
  abbr --add gp --position command git push
  abbr --add gc --position command git commit
  abbr --add gcm --position command --set-cursor git commit -m \"%\"
  abbr --add git-download-releases --position command dra download
  abbr --add ga. --position command git add .
  abbr --add gcommitstoday --position command begin\; git log --since=midnight --until=now --pretty=format:\"%h - %ar - %an: %s\"\;echo \"\"\; end
  abbr --add gcommitsweek --position command begin\; git log --since=$(get_monday_iso8601) --until=now --pretty=format:\"%h - %ar - %an: %s\"\;echo \"\"\; end
  abbr --add ga --position command git add
  abbr --add gcl --position command git clone
  
  # https://github.com/dweinstein/google-translate-cli
  abbr --add trl --position command trans
  abbr --add переведи --position command trans
  
  # yd-dlp
  abbr --add ytdl-audio --position command yt-dlp --remote-components ejs:github -f \'ba\' -x
  abbr --add ytdl-video --position command yt-dlp --remote-components ejs:github --embed-subs --sub-langs all --ppa \'EmbedSubtitle:-disposition:s:0 0\' -f \'bv[ext=mp4] +ba[ext=m4a]/best[ext=mp4]/best\' --merge-output-format mp4 -o \'Videos/%\(upload_date\>%Y-%m-%d\)s - %\(title\).197B \[\%\(id\)s\].%\(ext\)s\' --retries 100000 --fragment-retries 100000 --file-access-retries 100000 --extractor-retries 100000 --limit-rate 40M --retry-sleep fragment:exp=1:8 --sponsorblock-mark default --download-archive \'archive.ytdlp\'
  abbr --add ytdl-video-meta --position command yt-dlp --remote-components ejs:github --write-info-json --write-comments --add-metadata --parse-metadata \'\%\(title\)s:%\(meta_title\)s\' --parse-metadata \'\%\(uploader\)s\:\%\(meta_artist\)s\' --write-description --write-thumbnail --embed-thumbnail --write-annotations --write-playlist-metafiles --write-all-thumbnails --write-url-link --embed-subs --sub-langs all --ppa \'EmbedSubtitle\:\-disposition\:s\:0\ 0\' -f \'bv\[ext=mp4\] +ba\[ext=m4a\]/best\[ext=mp4\]/best\' --merge-output-format mp4 -o \'Videos/\%\(upload_date\>%Y-%m-%d\)s - \%\(title\).197B \[\%\(id\)s\].\%\(ext\)s\' --retries 100000 --fragment-retries 100000 --file-access-retries 100000 --extractor-retries 100000 --limit-rate 40M --retry-sleep fragment:exp=1:8 --sponsorblock-mark default --download-archive \'archive.ytdlp\'
  abbr --add ytdl-list --position command yt-dlp --remote-components ejs:github --flat-playlist --print id
  abbr --add twitch-download --position command yt-dlp --remote-components ejs:github --downloader aria2c --downloader-args aria2c\:\'-c -j 32 -s 32 -x 16 --file-allocation=none --optimize-concurrent-downloads=true --http-accept-gzip=true\'
  abbr --add soundcloud-download --position command yt-dlp --remote-components ejs:github --match-filter \'format_id \!\*\= preview\'
  
  # fastfetch
  abbr --add neofetch --position command fastfetch

  # claude
  abbr --add claude2 --position command env CLAUDE_CONFIG_DIR=\$HOME/.claude2 claude

  # codex
  set -gx CODEX_HOME $HOME/.codex
  set -gx CODEX_HOME_2 $HOME/.codex-2
  set -gx CODEX_HOME_3 $HOME/.codex-3
  abbr --add codex2 --position command env CODEX_HOME=\$HOME/.codex-2 codex
  abbr --add codex3 --position command env CODEX_HOME=\$HOME/.codex-3 codex

  # zellij
  # alias z in function
  abbr --add zls --position command zellij ls | grep -v "attach to resurrect"
  abbr --add zd  --position command zellij action new-pane --direction down
  abbr --add zr  --position command zellij action new-pane --direction right
  abbr --add z-  --position command zellij kill-session
  abbr --add z-- --position command zellij delete-session
  abbr --add zc  --position command zellij attach

  # mpv
  abbr --add mpvcli --position command mpv --no-config --vo=tct --really-quiet --profile=sw-fast --vo-tct-algo=half-blocks

  # btop
  abbr --add bntop --position command btop --config ~/configs/btop/bntop.conf -p 1

  # lsd
  abbr --add ls --position command lsd
  abbr --add la --position command lsd -A
  abbr --add ll --position command lsd -lAhg
  abbr --add tree --position command lsd --tree

  # bat
  abbr --add bat --position command bat --paging=never
  
  # awk
  abbr --add catwithfilename --position command awk "'FNR==1{print \"===\",FILENAME,\"===\"}; 1;'"
  
  # bcrypt
  abbr --add bcrypt --position command mkpasswd --method=bcrypt
  
  # macosspecific
  if test "$_platform" = Darwin
    # networksetup
    abbr --add listnetworkinterfaces --position command networksetup -listnetworkserviceorder
    abbr --add setroutes        --position command sudo networksetup -setadditionalroutes # name from listnetworinterfaces, ip, mask, router; multiple routes should be set through use of space between

    # gatekeeper
    abbr --add gatekeeper-disable --position command sudo spctl --master-disable
    abbr --add gatekeeper-enable  --position command sudo spctl --master-enable

    # power
    abbr --add macossafereboot      --position command sudo fdesetup authrestart
    abbr --add macossaferebootlater --position command sudo fdesetup authrestart -delayminutes -1
    abbr --add reboot --position command sudo reboot
    abbr --add macossleep --position command pmset sleepnow

    # keychain
    abbr --add macosunlockkeychain --position command security unlock-keychain

    # Keep unlocked SSH key copies only until the Mac locks, sleeps, logs out,
    # or restarts. Hammerspoon and a LaunchAgent remove this directory.
    function ssh --wraps ssh --description "SSH with temporary unlocked key copies"
      _ssh_with_temporary_unlocked_keys $argv
    end

    function mosh --wraps mosh --description "Mosh with temporary unlocked SSH key copies"
      set -l mosh_ssh "fish -c '_ssh_with_temporary_unlocked_keys \$argv' --"
      command mosh --ssh="$mosh_ssh" $argv
    end

    function ssh-once --wraps ssh --description "SSH without remembering key passphrases"
      echo "ssh-once: key passphrase will not be remembered" >&2
      command ssh -o AddKeysToAgent=no -o UseKeychain=no $argv
    end

    function sshunlock --description "Unlock temporary SSH key copies for hosts without connecting"
      if test (count $argv) -eq 0
        echo "Usage: sshunlock <host>..." >&2
        return 1
      end

      set -l failed 0
      for host in $argv
        set -l unlocked_keys (_ssh_unlock_identities -- "$host")
        set -l unlock_status $status
        if test $unlock_status -eq 130
          return 130
        else if test $unlock_status -ne 0
          set failed 1
        else if test (count $unlocked_keys) -eq 0
          echo "sshunlock: no identity files found for $host" >&2
          set failed 1
        end
      end

      return $failed
    end

    abbr --add sshunlockall --position command sshunlock hetzner beyondt workt oracle hostingby steamdecklocal proxmoxlocal oyanlocal fuckingm1

    # gdu homebrew
    alias gdu=gdu-go

    # dircolors homebrew
    alias dircolors=gdircolors

    # yt-dlp
    alias yt-dlp="yt-dlp --ffmpeg-location /opt/homebrew/bin/ffmpeg"

    #For compilers to find openssl@3 you may need to set:
    set -x LDFLAGS "-L/opt/homebrew/opt/openssl@3/lib"
    set -x CPPFLAGS "-I/opt/homebrew/opt/openssl@3/include"

    #For pkg-config to find openssl@3 you may need to set:
    set -x PKG_CONFIG_PATH "/opt/homebrew/opt/openssl@3/lib/pkgconfig"

    # VapourSynth plugin autoload path
    set -x VAPOURSYNTH_EXTRA_PLUGIN_PATH "/opt/homebrew/lib/vapoursynth"

    # orbstack
    source ~/.orbstack/shell/init2.fish 2>/dev/null || :
  end

  # sudo
  if test $_uid -eq 0
    # root
    abbr --add unmount --position command umount
    abbr --add iotop --position command sysctl kernel.task_delayacct=1 \&\& iotop \&\& sysctl kernel.task_delayacct=0
  else
    # not root
    abbr --add iotop --position command sudo sysctl kernel.task_delayacct=1 \&\& sudo iotop \&\& sudo sysctl kernel.task_delayacct=0
    abbr --add unmount --position command sudo umount
    abbr --add mount --position command sudo mount
    abbr --add zypper --position command sudo zypper
    abbr --add snap --position command sudo snap
    abbr --add yast --position command sudo yast
    if test "$_platform" != Darwin
      abbr --add reboot --position command sudo systemctl --force reboot
      abbr --add shutdown --position command sudo /usr/sbin/shutdown now
      abbr --add systemctl --position command sudo systemctl
    end
    abbr --add useradd --position command sudo useradd
    abbr --add userdel --position command sudo userdel
    abbr --add groupadd --position command sudo groupadd
    abbr --add usermod --position command sudo usermod
    abbr --add btrfs --position command sudo btrfs
    abbr --add mkfs.btrfs --position command sudo mkfs.btrfs
    abbr --add openvpn --position command sudo openvpn
    abbr --add iftop --position command sudo iftop
    abbr --add smbstatus --position command sudo smbstatus
    abbr --add apt --position command sudo apt
    abbr --add pacman --position command sudo pacman
  end

  # easy packet management
  switch $_platform
    case Linux
      # lunix
      if test -f /etc/os-release
        set -l os_id (grep '^ID=' /etc/os-release | cut -d= -f2 | tr -d '"')
        switch $os_id
          case rocky
            abbr --add updateall --position command sudo dnf clean all \&\& sudo dnf makecache \&\& sudo dnf upgrade -y
            abbr --add install   --position command sudo dnf install -y
            abbr --add uninstall --position command sudo dnf remove -y
          case arch
            abbr --add updateall --position command sudo pacman -Syu \&\& sudo pacman -Sc
            abbr --add install   --position command sudo pacman -S
            abbr --add uninstall --position command sudo pacman -Rns
            abbr --add updatemirrors --position command cp /etc/pacman.d/mirrorlist /etc/pacman.d/mirrorlist.bak \&\& sudo reflector --latest 20 --protocol https --sort rate --save /etc/pacman.d/mirrorlist \&\& sudo pacman -Syy
          case debian ubuntu droidian
            abbr --add updateall --position command sudo apt update \&\& sudo apt upgrade \&\& sudo apt dist-upgrade \&\& sudo apt autoremove
            abbr --add install   --position command sudo apt install
            abbr --add uninstall --position command sudo apt -y remove
          case opensuse-tumbleweed opensuse-leap
            abbr --add updateall --position command sudo zypper refresh \&\& sudo zypper dup
            abbr --add install   --position command sudo zypper -n install
            abbr --add uninstall --position command sudo zypper -n remove
          case alpine
            abbr --add updateall --position command apk upgrade --available
            abbr --add install   --position command apk add
            abbr --add uninstall --position command apk del
          case nixos
            abbr --add updateall --position command sudo nixos-rebuild switch --upgrade-all
            abbr --add install   --position command sudo micro /etc/nixos/packages.nix
            abbr --add uninstall --position command sudo micro /etc/nixos/packages.nix
          case '*'
            abbr --add updateall --position command echo "Unknown Linux distribution"
            abbr --add install   --position command echo "Unknown Linux distribution"
            abbr --add uninstall --position command echo "Unknown Linux distribution"
        end
      else
        abbr --add updateall --position command echo "Unknown Linux distribution"
        abbr --add install   --position command echo "Unknown Linux distribution"
        abbr --add uninstall --position command echo "Unknown Linux distribution"
      end
    case Darwin
      # mAcos
      if test $_uid -eq 0
        abbr --add updateall --position command sudo git -C /opt/macports-wine pull \&\& sudo port selfupdate \&\& sudo ~/configs/install_scripts/autopatch_qbittorrent_macports.sh \&\& sudo port upgrade outdated \&\& sudo port uninstall inactive \&\& sudo port reclaim --enable-reminders
      else
        abbr --add updateall --position command brew update \&\& brew upgrade --greedy \&\& brew cleanup --prune=all \&\& sudo git -C /opt/macports-wine pull \&\& sudo port selfupdate \&\& sudo ~/configs/install_scripts/autopatch_qbittorrent_macports.sh \&\& sudo port upgrade outdated \&\& sudo port uninstall inactive \&\& sudo port reclaim --enable-reminders
      end
      abbr --add install   --position command brew install
      abbr --add uninstall --position command brew remove
    case '*'
      # unsupported
      abbr --add updateall --position command echo "Unknown operating system"
      abbr --add install   --position command echo "Unknown operating system"
      abbr --add uninstall --position command echo "Unknown operating system"
  end

  ### FISH SPECIFIC
  # add back !!, !$ (as !!!) and r as in classic shells
  abbr --add !! --position anywhere --function __last_command
  abbr --add !!! --position anywhere --function __last_argument
  abbr --add r --position command --function __last_command
  abbr --add where --position command whereis

  # npm / node
  set -x npm_config_prefix "$HOME/.npm-global"
  set -x NODE_PATH "$HOME/.npm-global/lib/node_modules"

  ### ENVIRONMENT
  # you-should-use
  set -x YSU__MESSAGE_POSITION "after"
  set -x YSU__HARDCORE_MODE false
  set -x YSU__IGNORED_GLOBAL_ALIASES 'neofetch|cd\.\.|g|bi|sc'
    
  # telemetry
  # TODO: check up https://github.com/beatcracker/toptout/tree/master/examples
  set -x ET_NO_TELEMETRY "no telemetry"

  # systemd
  set -x SYSTEMD_PAGER ""
  set -x SYSTEMD_LESS ""

  # aider
  set -x AIDER_AUTO_COMMITS False

  # homebrew
  set -x HOMEBREW_AUTO_UPDATE_SECS 86400  # auto-update at most once every 24h
  set -x HOMEBREW_NO_ASK 1                # never prompt to confirm installs/upgrades
  set -x HOMEBREW_NO_INSTALL_CLEANUP 1    # don't auto-cleanup after install
  set -x HOMEBREW_NO_ENV_HINTS 1          # don't print "Hint: set HOMEBREW_..." nags

  # default editor
  if set -q SSH_CONNECTION
    set -x EDITOR micro
  else
    set -x EDITOR micro
  end

  # dircolors (generated output is stable until the binary or palette changes)
  set -l _dircolors_source "$HOME/configs/zsh/ZSH_CUSTOM/dircolors-solarized/dircolors.ansi-light"
  set -l _dircolors_name dircolors
  if test "$_platform" = Darwin
    set _dircolors_name gdircolors
  end
  set -l _dircolors_binary (command -s $_dircolors_name)
  set -l _cache_base $XDG_CACHE_HOME
  if test -z "$_cache_base"
    set _cache_base "$HOME/.cache"
  end
  set -l _dircolors_term (string replace -ra '[^A-Za-z0-9._-]' '_' -- "$TERM")
  # Empty/dumb TERM yields a ~20-byte stub (empty LS_COLORS) that would then
  # be reused by every TERM-less shell. Fall back to a full palette instead.
  if test -z "$_dircolors_term" -o "$_dircolors_term" = dumb
    set _dircolors_term xterm-256color
  end
  set -l _dircolors_cache "$_cache_base/fish/generated-init/v1-dircolors-$_dircolors_term-$version.fish"
  if test -n "$_dircolors_binary"; and test -f "$_dircolors_source"
    if not test -s "$_dircolors_cache"; or test "$_dircolors_binary" -nt "$_dircolors_cache"; or test "$_dircolors_source" -nt "$_dircolors_cache"
      command mkdir -p (dirname "$_dircolors_cache")
      set -l _dircolors_temp (command mktemp "$_dircolors_cache.XXXXXX")
      if env TERM=$_dircolors_term command "$_dircolors_binary" -c "$_dircolors_source" >"$_dircolors_temp"
        command mv -f "$_dircolors_temp" "$_dircolors_cache"
      else
        command rm -f "$_dircolors_temp"
      end
    end
    test -s "$_dircolors_cache"; and source "$_dircolors_cache"
  end
  # TODO: separate from zsh configs

  # pisces
  set -x pisces_only_insert_at_eol 1

  # sponge
  set -x sponge_purge_only_on_exit true

  # rust
  set -x RUST_BACKTRACE full

  # theos
  set -x THEOS ~/theos

  # Alpine bs
  if not set -q USER
    if type -q id
      set -x USER (id -un)
    else if type -q whoami
      set -x USER (whoami)
    else
      set -x USER unknown
    end
  end
  if not set -q SHELL
    if not set -q USER
      set USER (id -un ^/dev/null)
    end

    if type -q getent
      set -x SHELL (getent passwd $USER | cut -d: -f7)
    else
      set -x SHELL (awk -F: -v u="$USER" '$1==u{print $NF}' /etc/passwd ^/dev/null)
    end
  
    if test -z "$SHELL"
      set -x SHELL /bin/sh
    end
  end

  ### NO STUPID ENCODINGS
  # C.UTF-8, not en_US.UTF-8: fish and other Nix binaries run against a Nix glibc
  # that only ships C.UTF-8, so en_US.UTF-8 fails to load and Qt tools fall back
  # to plain C (ANSI_X3.4-1968) and warn. C.UTF-8 gives UTF-8 + C-order sort.
  set -x LC_ALL C.UTF-8
  set -x LANG C.UTF-8
  set -e LANGUAGE
  set -e LC_COLLATE
  set -e LC_CTYPE

  ### SSH AGENT
  if test "$_platform" = Darwin
    set -l ssh_agent_dir "$HOME/.ssh/agent"
    test -d "$ssh_agent_dir"; or command mkdir -p -m 700 "$ssh_agent_dir"
    set -gx SSH_AUTH_SOCK "$ssh_agent_dir/fish-agent.sock"

    command ssh-add -l >/dev/null 2>&1
    if test $status -gt 1
      command rm -f "$SSH_AUTH_SOCK"
      eval (command ssh-agent -c -a "$SSH_AUTH_SOCK") >/dev/null
    end
  else if not set -q SSH_AUTH_SOCK
    eval (ssh-agent -c) > /dev/null
  end

  ### INIT
  if not test -f ~/configs/.init
    git config --global core.pager ""
    touch ~/configs/.init
  end

  ### EXTERNAL PROGRAMS INIT
  #zoxide init fish | source
  __cached_command_init pay-respects pay-respects fish --alias fuck

  # extend pay-respects command-not-found with brew which-formula on macOS
  if test "$_platform" = Darwin
    function fish_command_not_found --on-event fish_command_not_found
      eval $(_PR_LAST_COMMAND="$argv" _PR_ALIAS="$(alias)" _PR_SHELL="fish" _PR_MODE="cnf" "pay-respects")
      set -l formula (brew which-formula $argv[1] 2>/dev/null)
      if test -n "$formula"
        echo "fish: Found in Homebrew formula: $formula"
        echo "  brew install $formula"
      end
    end
  end
  __cached_command_init fzf fzf --fish
  if test -f $HOME/.autojump/share/autojump/autojump.fish
    source $HOME/.autojump/share/autojump/autojump.fish
  else if test -f /usr/share/autojump/autojump.fish
    source /usr/share/autojump/autojump.fish
  else if test -f /opt/homebrew/share/autojump/autojump.fish
    source /opt/homebrew/share/autojump/autojump.fish
  end
  
  __cached_command_init starship starship init fish --print-full-init
  # enable_transience  # enabling transient shell in starship

  test -e "$HOME/.iterm2_shell_integration.fish"; and source "$HOME/.iterm2_shell_integration.fish"
end

# Added by LM Studio CLI (lms)
set -gx PATH $PATH /Users/egigoka/.cache/lm-studio/bin
# End of LM Studio CLI section

export PATH="$PATH:$HOME/.local/bin"


# Added by Antigravity CLI installer
set -gx PATH "/Users/egigoka/.local/bin" $PATH
