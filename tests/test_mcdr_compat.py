from mcqqbot.mcdr_compat import SystemChatVanillaHandler


def test_handler_parses_plain_and_system_chat_player_messages():
    handler = SystemChatVanillaHandler()

    plain = handler.parse_server_stdout('[16:49:38] [Server thread/INFO]: <iL6hua> hello')
    assert plain.is_player is True
    assert plain.player == 'iL6hua'
    assert plain.content == 'hello'

    styled = handler.parse_server_stdout(
        '[16:49:38] [Server thread/INFO]: System chat: <iL6hua> Styled Chat hello'
    )
    assert styled.is_player is True
    assert styled.player == 'iL6hua'
    assert styled.content == 'Styled Chat hello'

    unsigned = handler.parse_server_stdout(
        '[16:49:38] [Server thread/INFO]: System chat: [Not Secure] <Alex> hi'
    )
    assert unsigned.is_player is True
    assert unsigned.player == 'Alex'
    assert unsigned.content == 'hi'


def test_handler_does_not_treat_other_system_chat_as_player_chat():
    handler = SystemChatVanillaHandler()
    info = handler.parse_server_stdout('[16:49:38] [Server thread/INFO]: System chat: Steve left the game')
    assert info.is_player is False
    assert info.player is None

    info = handler.parse_server_stdout(
        '[16:49:38] [Server thread/INFO]: System chat: Alex has made the advancement [Stone Age]'
    )
    assert info.is_player is False
    assert info.content == 'System chat: Alex has made the advancement [Stone Age]'


def test_handler_keeps_system_chat_inside_player_message():
    handler = SystemChatVanillaHandler()
    info = handler.parse_server_stdout(
        '[16:49:38] [Server thread/INFO]: System chat: <Steve> System chat: <Alex> hi'
    )
    assert info.is_player is True
    assert info.player == 'Steve'
    assert info.content == 'System chat: <Alex> hi'
