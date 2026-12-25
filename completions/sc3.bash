# bash completion for sc3 (OpenSC3)
_sc3_completions() {
    local cur prev cmd
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD - 1]}"
    cmd="${COMP_WORDS[1]}"

    local cmds="doctor status descriptor dump listen live state params set profile undo daemon factory watch ab voice electric overlay install uninstall"
    local profiles="podcast stream radio studio clean factory"
    local voices="clear male female robot monster baby elder hall radio_fx"
    local keys="off Ab A Bb B C Db D Eb E F Gb G X chromatic"
    local tiers="dsp_safe dsp_full"

    if [[ $COMP_CWORD -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$cmds" -- "$cur") )
        return 0
    fi

    case "$prev" in
        --tier)
            COMPREPLY=( $(compgen -W "$tiers" -- "$cur") )
            return 0
            ;;
        --format)
            COMPREPLY=( $(compgen -W "json waybar" -- "$cur") )
            return 0
            ;;
        --snap)
            COMPREPLY=( $(compgen -W "n u l" -- "$cur") )
            return 0
            ;;
        --accuracy)
            COMPREPLY=( $(compgen -W "0 1 2 3 4 5 6 7 8 9 10" -- "$cur") )
            return 0
            ;;
        --topics)
            COMPREPLY=( $(compgen -W "state levels job config" -- "$cur") )
            return 0
            ;;
        --from|-o|--output|--socket)
            COMPREPLY=( $(compgen -f -- "$cur") )
            return 0
            ;;
    esac

    case "$cmd" in
        status|state)
            COMPREPLY=( $(compgen -W "--direct" -- "$cur") )
            ;;
        dump)
            COMPREPLY=( $(compgen -W "-o --output" -- "$cur") )
            ;;
        set)
            COMPREPLY=( $(compgen -W "--from --direct --tier --dry-run --write" -- "$cur") )
            ;;
        profile)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "list show diff apply" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "--from --direct --tier --dry-run --write" -- "$cur") )
            elif [[ "$prev" == "show" || "$prev" == "diff" || "$prev" == "apply" ]]; then
                COMPREPLY=( $(compgen -W "$profiles" -- "$cur") )
            fi
            ;;
        undo|ab)
            COMPREPLY=( $(compgen -W "--direct --tier --dry-run --write" -- "$cur") )
            ;;
        daemon)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "run status" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "--socket --fake" -- "$cur") )
            fi
            ;;
        factory)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "capture import" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "-o --output" -- "$cur") )
            fi
            ;;
        watch)
            COMPREPLY=( $(compgen -W "--topics --format --once --socket" -- "$cur") )
            ;;
        voice)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "list show apply" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                COMPREPLY=( $(compgen -W "--direct --tier --dry-run --write" -- "$cur") )
            elif [[ "$prev" == "show" || "$prev" == "apply" ]]; then
                COMPREPLY=( $(compgen -W "$voices" -- "$cur") )
            fi
            ;;
        electric)
            if [[ $COMP_CWORD -eq 2 && "$cur" != -* ]]; then
                COMPREPLY=( $(compgen -W "$keys" -- "$cur") )
            else
                COMPREPLY=( $(compgen -W "--snap --accuracy --direct --tier --dry-run --write" -- "$cur") )
            fi
            ;;
        overlay)
            COMPREPLY=( $(compgen -W "--url --check --socket" -- "$cur") )
            ;;
        install)
            COMPREPLY=( $(compgen -W "--autostart --daemon --completions --dry-run" -- "$cur") )
            ;;
        uninstall)
            COMPREPLY=( $(compgen -W "--dry-run" -- "$cur") )
            ;;
    esac
    return 0
}

complete -F _sc3_completions sc3
