from app.sentences import SentenceSplitter, clean_for_speech


def stream(text: str, step: int = 3, **kw) -> tuple[list[str], list[int]]:
    """Feed text in small deltas like an LLM stream; return sentences and the delta index each came out at."""
    sp, out, at = SentenceSplitter(**kw), [], []
    for i in range(0, len(text), step):
        for s in sp.push(text[i : i + step]):
            out.append(s)
            at.append(i)
    out += sp.flush()
    return out, at


def test_basic_english_and_spanish():
    assert stream("Hello there! How can I help you today? Bye.")[0] == ["Hello there!", "How can I help you today?", "Bye."]
    assert stream("Buenos días. ¿En qué puedo ayudarle? ¡Claro que sí!")[0] == [
        "Buenos días.", "¿En qué puedo ayudarle?", "¡Claro que sí!"]


def test_first_sentence_is_released_before_the_stream_ends():
    text = "Buenos días, gracias por llamar. Ahora mismo no tengo esa información, pero puedo tomarle un mensaje."
    sentences, at = stream(text, step=4)
    assert sentences[0] == "Buenos días, gracias por llamar."
    assert at[0] < len(text) // 2  # emitted as soon as the space after "." arrived


def test_abbreviations_numbers_and_initials_do_not_split():
    text = "La Sra. García le llamará a las 9.30 de la mañana. Mr. Smith paid 3.5 euros. J. K. Rowling wrote it."
    assert stream(text)[0] == [
        "La Sra. García le llamará a las 9.30 de la mañana.", "Mr. Smith paid 3.5 euros.", "J. K. Rowling wrote it."]


def test_sentence_ending_in_number_still_splits():
    assert stream("Su número es el 345. Gracias.")[0] == ["Su número es el 345.", "Gracias."]


def test_quotes_ellipsis_and_newlines():
    assert stream('Ella dijo "vale." Entonces... seguimos.\nOtra línea')[0] == [
        'Ella dijo "vale."', "Entonces...", "seguimos.", "Otra línea"]


def test_long_clause_soft_split_at_comma():
    text = ("Lo siento mucho, pero en este momento no dispongo de la información sobre los horarios de apertura de la oficina, "
            "aunque con mucho gusto puedo tomarle un mensaje")
    sentences, _ = stream(text, soft_split_chars=80)
    assert len(sentences) == 2 and sentences[0].endswith("oficina,")


def test_flush_returns_unfinished_text_and_tiny_pieces_are_merged():
    sp = SentenceSplitter()
    assert sp.push("Vale") == []
    assert sp.flush() == ["Vale"]
    assert stream("A. Bien, gracias.")[0] == ["A. Bien, gracias."]  # "A." alone is too short


def test_clean_for_speech_removes_markdown_and_thinking():
    raw = "<think>internal</think>**Claro**: aquí tiene.\n- Opción *uno*\n1. Dos 😀 `code` [web](http://x)"
    assert clean_for_speech(raw) == "Claro: aquí tiene. Opción uno Dos code web"
