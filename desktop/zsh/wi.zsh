# Workstation Intelligence shell integration for zsh. Optional. Source it from .zshrc, after your plugins is fine
# and before is fine too:  source /path/to/wi.zsh   or   eval "$(wi shell-init zsh)"
#
# Settings, read as shell parameters when this file is sourced:
#   WI_BIN                that program, default wi
#   WI_LEADER             typing "?? your question" and Enter asks wi, default ??
#   WI_MISSING_COMMAND    1 suggests a typo fix or `nix shell` for a program that is not installed, default 0
#   WI_PREFILL            a command another program wants reviewed (the launcher): shown on the first prompt, not run
# Sets WI_SESSION (exported) so follow-up questions stay with this terminal.
# Nothing here starts a process while sourcing. The question is passed to `wi query -` on stdin as literal text:
# the shell never parses, globs or expands it, and it never enters history or the preexec/precmd hooks.

if [[ -o interactive && -o zle && -z ${_wi_loaded-} ]]; then
  typeset -g _wi_loaded=1
  zmodload zsh/datetime
  typeset -g WI_BIN=${WI_BIN:-wi} WI_LEADER=${WI_LEADER:-'??'} WI_MISSING_COMMAND=${WI_MISSING_COMMAND:-0}
  export WI_SESSION=z$$-$EPOCHSECONDS
  # Taken once and unset, so child shells do not inherit it.
  typeset -g _wi_prefill=${WI_PREFILL-}
  unset WI_PREFILL

  typeset -gi _wi_pending=0 _wi_index=0 _wi_isdraft=0
  typeset -g _wi_orig= _wi_declined= _wi_keymap=
  typeset -ga _wi_candidates=()

  _wi_available() {
    if [[ $WI_BIN == */* ]] then [[ -x $WI_BIN ]] else (( $+commands[$WI_BIN] )) fi
  }

  # "?? question" or a bare "??". Returns 1 when the line is not ours, so the caller accepts it normally.
  _wi_leader() {
    setopt localoptions extendedglob noksharrays noshwordsplit
    [[ -n $WI_LEADER && ( $BUFFER == "$WI_LEADER" || $BUFFER == "$WI_LEADER"[[:space:]]* ) ]] || return 1
    local question=${BUFFER#"$WI_LEADER"}
    question=${question##[[:space:]]#}
    question=${question%%[[:space:]]#}
    if ! _wi_available; then
      zle -I
      print -r -- "wi: $WI_BIN was not found. Set WI_BIN, or install wi."
      return 1
    fi
    POSTDISPLAY=
    zle -I
    local draft=
    if [[ -n $question ]]; then
      # fd 3 carries a drafted command back; wi's own output keeps the terminal as stdout, so colours stay.
      local tty
      exec {tty}>&1
      draft=$(print -rn -- "$question" | "$WI_BIN" query --draft-fd 3 - 3>&1 1>&$tty 2>&$tty)
      exec {tty}>&-
    else
      "$WI_BIN" queries
    fi
    BUFFER=
    CURSOR=0
    _wi_offer_draft "$draft"
    return 0
  }

  # A drafted command is data: one short printable line, placed on the prompt for review and never run here.
  _wi_offer_draft() {
    setopt localoptions noksharrays noshwordsplit
    [[ -n $1 && ${#1} -le 400 && $1 != *[^[:print:]]* ]] || return 0
    _wi_candidates=()
    _wi_orig=
    _wi_isdraft=1
    _wi_enter_pending
    BUFFER=$1
    CURSOR=${#BUFFER}
    zle -R
    zle -M "${2:-Suggested by the local model} · Enter runs · Esc clears"
  }

  _wi_enter_pending() {
    _wi_pending=1
    _wi_keymap=$KEYMAP
    bindkey -D wi-pending >/dev/null 2>&1
    bindkey -N wi-pending $KEYMAP
    bindkey -M wi-pending '^N' wi-next-candidate
    bindkey -M wi-pending '^[' wi-restore-draft
    zle -K wi-pending
  }

  # A plain missing command: one line, a plain first word that nothing in the shell can run or cd into.
  _wi_simple_word() {
    setopt localoptions extendedglob noksharrays noshwordsplit
    [[ $BUFFER != *$'\n'* && $BUFFER != *('$('|'`'|'<('|'>('|'=(')* ]] || return 1
    local -a tokens=("${(@z)BUFFER}")
    (( $#tokens )) || return 1
    local token word=$tokens[1]
    for token in $tokens; do
      [[ $token == (|[0-9]##)[\|\&\;\<\>\(\)\{\}]* || $token == '#'* || $token == '!'* ]] && return 1
    done
    [[ $word == [A-Za-z0-9][A-Za-z0-9._+-]# && ${#word} -le 64 ]] || return 1
    case $word in sudo|doas|command|exec|noglob|nocorrect|time|builtin|env|coproc) return 1 ;; esac
    whence -w -- $word >/dev/null 2>&1 && return 1
    [[ $word == *.* ]] && (( $+saliases[${word:e}] )) && return 1
    if [[ -o autocd || -o cdablevars ]]; then
      [[ -e $word || -n ${nameddirs[$word]-} || -n ${(P)word-} ]] && return 1
      local d
      for d in $cdpath; do [[ -d $d/$word ]] && return 1; done
    fi
    REPLY=$word
  }

  _wi_show() {
    setopt localoptions extendedglob noksharrays noshwordsplit
    local entry=$_wi_candidates[_wi_index] kind label text lead body rest
    local -a words
    kind=${entry%%$'\t'*}
    rest=${entry#*$'\t'}
    label=${rest%%$'\t'*}
    text=${rest#*$'\t'}
    lead=${_wi_orig%%[^[:space:]]*}
    body=${_wi_orig#$lead}
    case $kind in
      typo)
        words=(${(z)body})
        BUFFER=$lead$text${body#$words[1]}
        ;;
      run) BUFFER="$text $body" ;;
      *) BUFFER=$text ;;
    esac
    CURSOR=${#BUFFER}
    POSTDISPLAY=
    local hint="  Esc restore"
    (( $#_wi_candidates > 1 )) && hint="  ^N next$hint"
    local cap=$(( ${COLUMNS:-80} - $#hint - 1 ))
    zle -M "${label[1,cap]}$hint"
  }

  # Ask wi for candidates before the line runs. Returns 0 when a suggestion replaced the buffer.
  _wi_suggest() {
    setopt localoptions extendedglob noksharrays noshwordsplit
    _wi_available || return 1
    [[ $BUFFER == "$_wi_declined" ]] && return 1
    _wi_simple_word || return 1
    local word=$REPLY out line kind label text w ok
    local -a found
    out=$("$WI_BIN" missing --zsh -- $word 2>/dev/null) || [[ -n $out ]] || return 1
    local pat='[A-Za-z0-9._+#:/-]##'
    for line in ${(f)out}; do
      kind=${line%%$'\t'*}
      label=${${line#*$'\t'}%%$'\t'*}
      text=${${line#*$'\t'}#*$'\t'}
      [[ $line == *$'\t'*$'\t'* ]] || continue
      case $kind in
        typo) [[ $text == [A-Za-z0-9][A-Za-z0-9._+-]# && $text != $word ]] || continue ;;
        run) [[ $text == nix\ shell\ ${~pat}\ --command ]] || continue ;;
        shell) [[ $text == nix\ shell\ ${~pat} ]] || continue ;;
        *) continue ;;
      esac
      found+=("$kind"$'\t'"${label//[^[:print:]]/?}"$'\t'"$text")
    done
    (( $#found )) || return 1
    _wi_candidates=("${found[@]}")
    _wi_index=1
    _wi_orig=$BUFFER
    _wi_isdraft=0
    _wi_enter_pending
    _wi_show
  }

  _wi_accept_line() {
    if [[ -z $PREBUFFER ]]; then
      if (( _wi_pending )); then
        _wi_pending=0 _wi_isdraft=0
        _wi_declined=
      elif [[ $BUFFER != *$'\n'* ]]; then
        _wi_leader && return 0
        [[ $WI_MISSING_COMMAND == 1 ]] && _wi_suggest && return 0
      fi
    fi
    _wi_declined=
    zle _wi_orig_accept_line
  }

  _wi_next_candidate() {
    if (( _wi_pending && ! _wi_isdraft )); then
      _wi_index=$(( _wi_index % $#_wi_candidates + 1 ))
      _wi_show
    else
      zle down-line-or-history
    fi
  }

  _wi_restore_draft() {
    if (( _wi_pending )); then
      _wi_pending=0
      _wi_declined=$_wi_orig
      (( _wi_isdraft )) && _wi_declined=
      _wi_isdraft=0
      BUFFER=$_wi_orig
      CURSOR=${#BUFFER}
      zle -K ${_wi_keymap:-main}
      zle -M ''
    else
      zle vi-cmd-mode
    fi
  }

  _wi_line_init() {
    _wi_pending=0 _wi_isdraft=0 _wi_declined=
    local text=$_wi_prefill
    _wi_prefill=
    [[ -n $text ]] && _wi_offer_draft "$text" "Suggested command"
  }

  zle -A accept-line _wi_orig_accept_line
  zle -N accept-line _wi_accept_line
  zle -N wi-next-candidate _wi_next_candidate
  zle -N wi-restore-draft _wi_restore_draft
  autoload -Uz add-zle-hook-widget && add-zle-hook-widget line-init _wi_line_init
fi
