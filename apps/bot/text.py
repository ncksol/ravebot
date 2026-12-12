welcome_message = "Привет {name}. Добро пожаловать в нашу группу. Тут мы обсуждаем разную электронную музыку, делимся интересным треками и организовываем совместные походы на ивенты. Мы стараемся создавать атмосферу теплой домашней тусовки, а поэтому хорошо было бы чтобы окружающие хотя бы немного знали друг о друге. Посему расскажи пожалуйста немного о себе - кто ты, откуда, чем занимаешься, что (или кто) привело тебя к нам в группу и самое главное какие стили электронной музыки тебе наиболее близки (три самых любимых диджея?).\n\r<b>Для того чтобы представиться напиши сообщение в чат c тегом #whois. Если этого не сделать в течении пары часов, то злобный бот тебя кикнет.</b>"

success_message = "Спасибо {name}! Очень приятно познакомиться. Чтобы узнать побольше о группе и ее участниках кликай сюда, там вся полезная информация - https://npdgm.notion.site/npdgm/Nice-People-Dancing-to-Good-Music-3525966262c64a9e931a9d7b1dcda7e3."

help_message = "Вот ссылка на полезную информацию про группу: https://npdgm.notion.site/npdgm/Nice-People-Dancing-to-Good-Music-3525966262c64a9e931a9d7b1dcda7e3"

warn_message = "{name} все ещё не представились. У тебя есть еще полчаса прежде чем мы распрощаемся."

no_event_url_message = "Вы ссылку на ивент забыли."

unsupported_event_url_message = (
    "К сожалению, я пока умею создавать ивенты только с ra.co и dice.fm"
)

invalid_url_scheme_message = "Для безопасности можно использовать только HTTPS ссылки"

malformed_url_message = "Неправильный формат ссылки"

event_created_message = "Ивент добавлен в календарь. Оторвёмся!"

event_creation_error_message = "Упс! Что-то пошло не так. Нужно курить логи."

admin_access_error_message = "Ишь чего захотел!"

queue_user_not_found_message = "Кого? Нет такого человека в очереди..."

guest_list_success_message = "{name} провели через гест лист!"

kick_message = "{name}, not today. Sorry!"

kick_target_not_found_message = (
    "Кого кикать? Ответь на сообщение участника или упомяни его."
)

kick_stale_username_message = (
    "Не могу точно определить участника по нику (ник мог смениться). "
    "Ответь на его сообщение."
)

kick_forbidden_target_message = "Себя, бота и админов кикать нельзя."

kick_not_member_message = "Этого участника уже нет в группе."

kick_failed_message = "Не получилось кикнуть. Проверь, что у бота есть права на бан."

group_only_command_message = "Эта команда работает только в группе."

upcoming_events_header = "<u>На этой неделе мы гуляем тут:</u>\n\n"

no_upcoming_events_message = "А нигде мы не гуляем! Дома сидим."

calendar_unavailable_message = "Календарь сейчас недоступен. Попробуй чуть позже."

events_truncated_message = '…и ещё {count}. Все ивенты в <a href="{url}">календаре</a>.'

events_truncated_unlinked_message = "…и ещё {count}. Все ивенты в календаре."

duplicate_event_question_message = "Кажется такой ивент у нас уже есть. Оно?"

duplicate_event_message = "А такой ивент у нас уже есть."

duplicate_event_sent_as_chat_message = (
    "Кажется такой ивент у нас уже есть. Если всё равно хочешь его добавить, "
    "отправь /createevent ещё раз от своего имени, а не анонимно или от имени канала."
)

duplicate_event_create_button_text = "Создать ивент"

duplicate_event_skip_button_text = "Не создавать ивент"

duplicate_event_expired_message = (
    "Эта кнопка уже не работает. Отправь /createevent ещё раз."
)

duplicate_event_not_owner_message = "Эти кнопки только для того, кто добавлял ивент."

configured_announcement_set_message = (
    "Автообновление закрепленного анонса управляется настройками деплоя и уже включено."
)

configured_announcement_unset_message = "Автообновление закрепленного анонса управляется настройками деплоя и не отключается через /unset."
