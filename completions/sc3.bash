# bash completion for sc3 (OpenSC3)
_sc3_completions() {
    local cur prev cmd sub
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD - 1]}"
    cmd="${COMP_WORDS[1]}"
    sub="${COMP_WORDS[2]}"

    local cmds="doctor status descriptor dump listen live state config params set profile undo daemon factory watch ab voice electric overlay install uninstall"
    local profiles="podcast stream radio studio clean factory"
    local voices="clear male female robot monster baby elder hall radio_fx"
    local keys="off Ab A Bb B C Db D Eb E F Gb G X chromatic"
    local tiers="dsp_safe dsp_full"
    local topics="state notice write config section levels"
    local fakes="normal muted hw-muted onair onair-muted unknown-live disconnected no-access foreign error write write-onair"
    local sections="mic voice electric routing"
    local cfg_keys="safety.write_tier safety.cpu_ceiling_pct safety.ram_ceiling_pct safety.apply_mode polling.interval_ms polling.background_mode profiles.active profiles.auto_apply_on_hotplug profiles.hotplug_settle_ms profiles.on_button_overwrite profiles.ab_slot_b obs.enabled obs.overlay_ws_enabled obs.overlay_ws_port pipewire.companion_filter_node pipewire.warn_double_processing ui.language ui.close_to_tray"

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
            COMPREPLY=( $(compgen -W "$topics" -- "$cur") )
            return 0
            ;;
        --fake)
            COMPREPLY=( $(compgen -W "$fakes" -- "$cur") )
            return 0
            ;;
        --from|-o|--output|--socket|--config)
            COMPREPLY=( $(compgen -f -- "$cur") )
            return 0
            ;;
    esac

    case "$cmd" in
        doctor)
            COMPREPLY=( $(compgen -W "--json --report -o --output" -- "$cur") )
            ;;
        status)
            COMPREPLY=( $(compgen -W "--direct --json" -- "$cur") )
            ;;
        live)
            COMPREPLY=( $(compgen -W "--json" -- "$cur") )
            ;;
        state)
            COMPREPLY=( $(compgen -W "--direct" -- "$cur") )
            ;;
        dump)
            COMPREPLY=( $(compgen -W "-o --output" -- "$cur") )
            ;;
        config)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "path get set reset" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                case "$sub" in
                    get) COMPREPLY=( $(compgen -W "--json --direct --socket" -- "$cur") ) ;;
                    set|reset) COMPREPLY=( $(compgen -W "--direct --socket" -- "$cur") ) ;;
                esac
            elif [[ $COMP_CWORD -eq 3 && ( "$sub" == "get" || "$sub" == "set" || "$sub" == "reset" ) ]]; then
                COMPREPLY=( $(compgen -W "$cfg_keys" -- "$cur") )
            fi
            ;;
        params)
            COMPREPLY=( $(compgen -W "--tier --json" -- "$cur") )
            ;;
        set)
            COMPREPLY=( $(compgen -W "--from --direct --tier --dry-run --write" -- "$cur") )
            ;;
        profile)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "list show diff apply save delete duplicate rename export import" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                case "$sub" in
                    apply) COMPREPLY=( $(compgen -W "--from --direct --tier --dry-run --write" -- "$cur") ) ;;
                    diff) COMPREPLY=( $(compgen -W "--from --direct --tier" -- "$cur") ) ;;
                    save) COMPREPLY=( $(compgen -W "--from --direct --tier" -- "$cur") ) ;;
                    duplicate) COMPREPLY=( $(compgen -W "--title --direct --tier" -- "$cur") ) ;;
                    rename) COMPREPLY=( $(compgen -W "--title --direct" -- "$cur") ) ;;
                    delete) COMPREPLY=( $(compgen -W "--direct" -- "$cur") ) ;;
                    export) COMPREPLY=( $(compgen -W "-o --output --tier" -- "$cur") ) ;;
                    import) COMPREPLY=( $(compgen -W "--slug" -- "$cur") ) ;;
                    list|show) COMPREPLY=( $(compgen -W "--tier" -- "$cur") ) ;;
                esac
            elif [[ "$sub" == "import" ]]; then
                COMPREPLY=( $(compgen -f -- "$cur") )
            elif [[ "$prev" == "show" || "$prev" == "diff" || "$prev" == "apply" || "$prev" == "delete" || "$prev" == "duplicate" || "$prev" == "rename" || "$prev" == "export" ]]; then
                COMPREPLY=( $(compgen -W "$profiles" -- "$cur") )
            fi
            ;;
        undo)
            COMPREPLY=( $(compgen -W "--list --limit --json --direct --tier --dry-run --write" -- "$cur") )
            ;;
        ab)
            COMPREPLY=( $(compgen -W "--direct --tier --dry-run --write" -- "$cur") )
            ;;
        daemon)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "run status refresh cancel section" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                case "$sub" in
                    run) COMPREPLY=( $(compgen -W "--socket --config --fake" -- "$cur") ) ;;
                    *) COMPREPLY=( $(compgen -W "--socket --json" -- "$cur") ) ;;
                esac
            elif [[ "$sub" == "section" ]]; then
                COMPREPLY=( $(compgen -W "$sections" -- "$cur") )
            fi
            ;;
        factory)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "status capture import" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                case "$sub" in
                    status) COMPREPLY=( $(compgen -W "-o --output --json" -- "$cur") ) ;;
                    capture) COMPREPLY=( $(compgen -W "-o --output --direct --socket" -- "$cur") ) ;;
                    import) COMPREPLY=( $(compgen -W "-o --output" -- "$cur") ) ;;
                esac
            elif [[ "$sub" == "import" ]]; then
                COMPREPLY=( $(compgen -f -- "$cur") )
            fi
            ;;
        watch)
            COMPREPLY=( $(compgen -W "--topics --format --once --socket" -- "$cur") )
            ;;
        voice)
            if [[ $COMP_CWORD -eq 2 ]]; then
                COMPREPLY=( $(compgen -W "list show apply save delete duplicate rename export import" -- "$cur") )
            elif [[ "$cur" == -* ]]; then
                case "$sub" in
                    apply) COMPREPLY=( $(compgen -W "--direct --tier --dry-run --write" -- "$cur") ) ;;
                    save) COMPREPLY=( $(compgen -W "--from --direct --tier" -- "$cur") ) ;;
                    duplicate) COMPREPLY=( $(compgen -W "--title --direct --tier" -- "$cur") ) ;;
                    rename) COMPREPLY=( $(compgen -W "--title --direct" -- "$cur") ) ;;
                    delete) COMPREPLY=( $(compgen -W "--direct" -- "$cur") ) ;;
                    export) COMPREPLY=( $(compgen -W "-o --output --tier" -- "$cur") ) ;;
                    import) COMPREPLY=( $(compgen -W "--slug" -- "$cur") ) ;;
                    list|show) COMPREPLY=( $(compgen -W "--tier" -- "$cur") ) ;;
                esac
            elif [[ "$sub" == "import" ]]; then
                COMPREPLY=( $(compgen -f -- "$cur") )
            elif [[ "$prev" == "show" || "$prev" == "apply" || "$prev" == "delete" || "$prev" == "duplicate" || "$prev" == "rename" || "$prev" == "export" ]]; then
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
