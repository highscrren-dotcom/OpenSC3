# fish completion for sc3 (OpenSC3)
set -l sc3_cmds doctor status descriptor dump listen live state config params set profile undo daemon factory watch ab voice electric overlay install uninstall
set -l sc3_profiles podcast stream radio studio clean factory
set -l sc3_voices clear male female robot monster baby elder hall radio_fx
set -l sc3_keys off Ab A Bb B C Db D Eb E F Gb G X chromatic
set -l sc3_tiers dsp_safe dsp_full
set -l sc3_topics state notice write config section levels
set -l sc3_fakes normal muted hw-muted onair onair-muted unknown-live disconnected no-access foreign error write write-onair
set -l sc3_sections mic voice electric routing
set -l sc3_cfg_keys \
    safety.write_tier safety.cpu_ceiling_pct safety.ram_ceiling_pct safety.apply_mode \
    polling.interval_ms polling.background_mode \
    profiles.active profiles.auto_apply_on_hotplug profiles.hotplug_settle_ms profiles.on_button_overwrite profiles.ab_slot_b \
    obs.enabled obs.overlay_ws_enabled obs.overlay_ws_port \
    pipewire.companion_filter_node pipewire.warn_double_processing \
    ui.language ui.close_to_tray

set -l sc3_profile_actions list show diff apply save delete duplicate rename export import
set -l sc3_voice_actions list show apply save delete duplicate rename export import
set -l sc3_config_actions path get set reset
set -l sc3_daemon_actions run status refresh cancel section
set -l sc3_factory_actions status capture import

complete -c sc3 -f
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a doctor -d 'Проверить подключение, udev и зависимости'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a status -d 'Сводка состояния SC3'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a descriptor -d 'HID-дескриптор интерфейса 4'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a dump -d 'Полный дамп узлов (только чтение)'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a listen -d 'Слушать события кнопок'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a live -d 'Статус эфира/записи OBS'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a state -d 'Состояние в JSON'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a config -d 'Конфигурация OpenSC3'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a params -d 'Список записываемых параметров'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a set -d 'Установить параметр'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a profile -d 'Профили звука'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a undo -d 'Откатить последний сеанс записи'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a daemon -d 'Служба пользователя sc3d'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a factory -d 'Эталонный снимок без имён прошивки'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a watch -d 'Поток событий sc3d (JSON / Waybar)'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a ab -d 'Переключение A/B профилей'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a voice -d 'Пресеты и пользовательские голоса'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a electric -d 'Автотюн ELECTRIC'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a overlay -d 'URL и проверка оверлея OBS'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a install -d 'Установить ярлык, значки, службу, автодополнение'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a uninstall -d 'Удалить установленные файлы по манифесту'

# Общие флаги
complete -c sc3 -n "__fish_seen_subcommand_from doctor status live params" -l json -d 'Вывод в JSON'
complete -c sc3 -n "__fish_seen_subcommand_from doctor" -l report -d 'Обезличенный пакет отчёта об ошибке'
complete -c sc3 -n "__fish_seen_subcommand_from doctor" -s o -l output -rF -d 'Файл вывода отчёта'
complete -c sc3 -n "__fish_seen_subcommand_from status state config set profile undo ab voice electric" -l direct -d 'В обход sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from set undo ab electric" -l dry-run -d 'Только план и кадры'
complete -c sc3 -n "__fish_seen_subcommand_from set undo ab electric" -l write -d 'Отправить в SC3 (вне эфира)'
complete -c sc3 -n "__fish_seen_subcommand_from params set profile undo ab voice electric" -l tier -xa "$sc3_tiers" -d 'Уровень допуска записи'

# config
complete -c sc3 -n "__fish_seen_subcommand_from config; and not __fish_seen_subcommand_from $sc3_config_actions" -a "$sc3_config_actions"
complete -c sc3 -n "__fish_seen_subcommand_from config; and __fish_seen_subcommand_from get set reset" -a "$sc3_cfg_keys"
complete -c sc3 -n "__fish_seen_subcommand_from config; and __fish_seen_subcommand_from get" -l json -d 'Вывод в JSON'
complete -c sc3 -n "__fish_seen_subcommand_from config" -l socket -rF -d 'Путь к сокету sc3d'

# profile
complete -c sc3 -n "__fish_seen_subcommand_from profile; and not __fish_seen_subcommand_from $sc3_profile_actions" -a "$sc3_profile_actions"
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from show diff apply delete duplicate rename export" -a "$sc3_profiles"
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from apply" -l dry-run -d 'Только план и кадры'
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from apply" -l write -d 'Отправить в SC3 (вне эфира)'
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from diff apply save" -l from -rF -d 'Дамп JSON'
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from duplicate rename" -l title -r -d 'Новый заголовок'
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from import" -l slug -r -d 'Имя (slug) профиля'
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from export" -s o -l output -rF -d 'Файл вывода'
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from import" -F

# set / undo / dump
complete -c sc3 -n "__fish_seen_subcommand_from set" -l from -rF -d 'Дамп JSON для сухого прогона'
complete -c sc3 -n "__fish_seen_subcommand_from undo" -l list -d 'Показать последние сеансы журнала'
complete -c sc3 -n "__fish_seen_subcommand_from undo" -l limit -r -d 'Сколько последних сеансов показать'
complete -c sc3 -n "__fish_seen_subcommand_from undo" -l json -d 'Вывести историю в JSON (с --list)'
complete -c sc3 -n "__fish_seen_subcommand_from dump" -s o -l output -rF -d 'Файл вывода'

# daemon
complete -c sc3 -n "__fish_seen_subcommand_from daemon; and not __fish_seen_subcommand_from $sc3_daemon_actions" -a "$sc3_daemon_actions"
complete -c sc3 -n "__fish_seen_subcommand_from daemon; and __fish_seen_subcommand_from section" -a "$sc3_sections"
complete -c sc3 -n "__fish_seen_subcommand_from daemon" -l socket -rF -d 'Путь к сокету sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from daemon; and __fish_seen_subcommand_from run" -l config -rF -d 'Путь к config.toml'
complete -c sc3 -n "__fish_seen_subcommand_from daemon; and __fish_seen_subcommand_from run" -l fake -xa "$sc3_fakes" -d 'Сценарий поддельного устройства'
complete -c sc3 -n "__fish_seen_subcommand_from daemon; and __fish_seen_subcommand_from status refresh cancel section" -l json -d 'Вывод в JSON'

# factory
complete -c sc3 -n "__fish_seen_subcommand_from factory; and not __fish_seen_subcommand_from $sc3_factory_actions" -a "$sc3_factory_actions"
complete -c sc3 -n "__fish_seen_subcommand_from factory" -s o -l output -rF -d 'Файл снимка'
complete -c sc3 -n "__fish_seen_subcommand_from factory; and __fish_seen_subcommand_from status" -l json -d 'Вывод в JSON'
complete -c sc3 -n "__fish_seen_subcommand_from factory; and __fish_seen_subcommand_from capture" -l direct -d 'В обход sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from factory; and __fish_seen_subcommand_from capture" -l socket -rF -d 'Путь к сокету sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from factory; and __fish_seen_subcommand_from import" -F

# watch
complete -c sc3 -n "__fish_seen_subcommand_from watch" -l format -xa 'json waybar'
complete -c sc3 -n "__fish_seen_subcommand_from watch" -l topics -xa "$sc3_topics"
complete -c sc3 -n "__fish_seen_subcommand_from watch" -l once -d 'Один снимок и выход'
complete -c sc3 -n "__fish_seen_subcommand_from watch" -l socket -rF -d 'Путь к сокету sc3d'

# voice
complete -c sc3 -n "__fish_seen_subcommand_from voice; and not __fish_seen_subcommand_from $sc3_voice_actions" -a "$sc3_voice_actions"
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from show apply delete duplicate rename export" -a "$sc3_voices"
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from apply" -l dry-run -d 'Только план и кадры'
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from apply" -l write -d 'Отправить в SC3 (вне эфира)'
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from save" -l from -rF -d 'Дамп JSON'
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from duplicate rename" -l title -r -d 'Новый заголовок'
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from import" -l slug -r -d 'Имя (slug) голоса'
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from export" -s o -l output -rF -d 'Файл вывода'
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from import" -F

# electric
complete -c sc3 -n "__fish_seen_subcommand_from electric" -a "$sc3_keys"
complete -c sc3 -n "__fish_seen_subcommand_from electric" -l snap -xa 'n u l'
complete -c sc3 -n "__fish_seen_subcommand_from electric" -l accuracy -xa '0 1 2 3 4 5 6 7 8 9 10'

# overlay / install / uninstall
complete -c sc3 -n "__fish_seen_subcommand_from overlay" -l url -d 'Только URL'
complete -c sc3 -n "__fish_seen_subcommand_from overlay" -l check -d 'Проверить /health'
complete -c sc3 -n "__fish_seen_subcommand_from overlay" -l socket -rF -d 'Путь к сокету sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from install" -l autostart -d 'Автозапуск в трей'
complete -c sc3 -n "__fish_seen_subcommand_from install" -l daemon -d 'Служба пользователя sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from install" -l completions -d 'Автодополнение fish/bash/zsh'
complete -c sc3 -n "__fish_seen_subcommand_from install uninstall" -l dry-run -d 'Только показать список'
