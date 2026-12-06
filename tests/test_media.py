from esphome_voice_http_proxy.media import MediaStore


def test_files_expire():
    media = MediaStore("http://proxy.example:8000", ttl_seconds=0)
    name = media.add(b"RIFF").rsplit("/", 1)[1]

    assert media.get(name) is None


def test_names_are_unguessable_and_distinct():
    media = MediaStore("http://proxy.example:8000")

    assert media.add(b"a") != media.add(b"a")
