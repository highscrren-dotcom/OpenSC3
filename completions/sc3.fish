# fish completion for sc3 (OpenSC3)
set -l sc3_cmds doctor status descriptor dump listen live state params set profile undo daemon factory watch ab voice electric overlay install uninstall
set -l sc3_profiles podcast stream radio studio clean factory
set -l sc3_voices clear male female robot monster baby elder hall radio_fx
set -l sc3_keys off Ab A Bb B C Db D Eb E F Gb G X chromatic
set -l sc3_tiers dsp_safe dsp_full

complete -c sc3 -f
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a doctor -d 'Проверить подключение, udev и зависимости'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a status -d 'Сводка состояния SC3'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a descriptor -d 'HID-дескриптор интерфейса 4'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a dump -d 'Полный дамп узлов (только чтение)'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a listen -d 'Слушать события кнопок'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a live -d 'Статус эфира/записи OBS'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a state -d 'Состояние в JSON'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a params -d 'Список записываемых параметров'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a set -d 'Установить параметр'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a profile -d 'Профили звука'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a undo -d 'Откатить последний сеанс записи'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a daemon -d 'Служба пользователя sc3d'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a factory -d 'Эталонный снимок без имён прошивки'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a watch -d 'Поток событий sc3d (JSON / Waybar)'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a ab -d 'Переключение A/B профилей'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a voice -d 'Пресеты голосов'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a electric -d 'Автотюн ELECTRIC'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a overlay -d 'URL и проверка оверлея OBS'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a install -d 'Установить ярлык, значки, службу, автодополнение'
complete -c sc3 -n "not __fish_seen_subcommand_from $sc3_cmds" -a uninstall -d 'Удалить установленные файлы по манифесту'

complete -c sc3 -n "__fish_seen_subcommand_from status state set profile undo ab voice electric" -l direct -d 'В обход sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from set profile undo ab voice electric" -l dry-run -d 'Только план и кадры'
complete -c sc3 -n "__fish_seen_subcommand_from set profile undo ab voice electric" -l write -d 'Отправить в SC3 (вне эфира)'
complete -c sc3 -n "__fish_seen_subcommand_from set profile undo ab voice electric" -l tier -xa "$sc3_tiers" -d 'Уровень допуска записи'

complete -c sc3 -n "__fish_seen_subcommand_from profile; and not __fish_seen_subcommand_from list show diff apply" -a 'list show diff apply'
complete -c sc3 -n "__fish_seen_subcommand_from profile; and __fish_seen_subcommand_from show diff apply" -a "$sc3_profiles"
complete -c sc3 -n "__fish_seen_subcommand_from profile" -l from -rF -d 'Дамп JSON для сухого прогона'
complete -c sc3 -n "__fish_seen_subcommand_from set" -l from -rF -d 'Дамп JSON для сухого прогона'

complete -c sc3 -n "__fish_seen_subcommand_from dump" -s o -l output -rF -d 'Файл вывода'
complete -c sc3 -n "__fish_seen_subcommand_from daemon" -a 'run status'
complete -c sc3 -n "__fish_seen_subcommand_from daemon watch overlay" -l socket -rF -d 'Путь к сокету sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from daemon" -l fake -xa 'normal muted hw-muted on-air'
complete -c sc3 -n "__fish_seen_subcommand_from factory" -a 'capture import'
complete -c sc3 -n "__fish_seen_subcommand_from factory" -s o -l output -rF -d 'Файл снимка'

complete -c sc3 -n "__fish_seen_subcommand_from watch" -l format -xa 'json waybar'
complete -c sc3 -n "__fish_seen_subcommand_from watch" -l topics -xa 'state levels job config'
complete -c sc3 -n "__fish_seen_subcommand_from watch" -l once -d 'Один снимок и выход'

complete -c sc3 -n "__fish_seen_subcommand_from voice; and not __fish_seen_subcommand_from list show apply" -a 'list show apply'
complete -c sc3 -n "__fish_seen_subcommand_from voice; and __fish_seen_subcommand_from show apply" -a "$sc3_voices"

complete -c sc3 -n "__fish_seen_subcommand_from electric" -a "$sc3_keys"
complete -c sc3 -n "__fish_seen_subcommand_from electric" -l snap -xa 'n u l'
complete -c sc3 -n "__fish_seen_subcommand_from electric" -l accuracy -xa '0 1 2 3 4 5 6 7 8 9 10'

complete -c sc3 -n "__fish_seen_subcommand_from overlay" -l url -d 'Только URL'
complete -c sc3 -n "__fish_seen_subcommand_from overlay" -l check -d 'Проверить /health'

complete -c sc3 -n "__fish_seen_subcommand_from install" -l autostart -d 'Автозапуск в трей'
complete -c sc3 -n "__fish_seen_subcommand_from install" -l daemon -d 'Служба пользователя sc3d'
complete -c sc3 -n "__fish_seen_subcommand_from install" -l completions -d 'Автодополнение fish/bash/zsh'
complete -c sc3 -n "__fish_seen_subcommand_from install uninstall" -l dry-run -d 'Только показать список'
