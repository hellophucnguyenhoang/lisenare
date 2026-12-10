import io
import math
import re
import string
from difflib import get_close_matches

import enchant
import pykakasi
import soundfile as sf
import spacy
import torch
from kokoro import KModel, KPipeline
from nltk.stem import LancasterStemmer
from phonemizer import phonemize
from phonemizer.separator import Separator
from sentence_transformers import SentenceTransformer, util
from wordfreq import word_frequency

from config import logger
from shared.schemas.text import PhonemeAnalysisResponse


class TextService:
    def __init__(self):
        # Determine device (GPU if available, else CPU)
        self.device = "cuda" if torch.cuda.is_available() else "cpu"

        # 1. Load Similarity Models
        self.similarity_model_en = SentenceTransformer(
            "./models/all-MiniLM-L6-v2",  # (384 dim)
            device=self.device,
            local_files_only=True,
        )
        self.similarity_model_ja = SentenceTransformer(
            "./models/ruri-v3-70m",  # (384 dim)
            device=self.device,
            local_files_only=True,
        )

        # 2. Load text to speech model
        model_dir = "./models/Kokoro-82M"
        kokoro_model = KModel(
            config=f"{model_dir}/config.json",
            model=f"{model_dir}/kokoro-v1_0.pth",
        )
        self.tts_pipeline_en = KPipeline(
            lang_code="a",
            model=kokoro_model,
            device=self.device,
        )
        self.tts_pipeline_jp = KPipeline(
            lang_code="ja",
            model=kokoro_model,
            device=self.device,
        )
        logger.info(f"Running TextService inference on: {self.device}")

        # 3. Dictionary checker for spell checking and word validation
        self.dict_checker = enchant.Dict("en_US")

        # 4. Lancaster Stemmer for aggressive linguistic stemming
        self.stemmer = LancasterStemmer()

        # 5. Spacy model for lemmatization
        self.nlp = spacy.load("en_core_web_sm")

        # 6. pykakasi for Japanese phonetic/romaji conversion
        self.kks = pykakasi.kakasi()

    def get_similarity(self, s1: str, s2: str, lang: str = "en") -> float:
        """Computes semantic similarity score between two sentences."""
        model = (
            self.similarity_model_ja
            if lang == "ja"
            else self.similarity_model_en
        )

        # Create a translation table that maps all punctuation to None
        translator = str.maketrans("", "", string.punctuation)

        # Remove punctuation from both strings
        s1_clean = s1.translate(translator)
        s2_clean = s2.translate(translator)

        # Process cleaned strings
        embeddings = model.encode(
            [s1_clean, s2_clean],
            convert_to_tensor=True,
        )
        score = util.cos_sim(embeddings[0], embeddings[1])
        return float(score.item())

    def get_embeddings(
        self,
        texts: list[str],
        lang: str = "en",
        is_query: bool = False,
    ) -> tuple[list[list[float]], str]:
        """Generate normalized 384-dimensional sentence embeddings using the appropriate model."""
        if not texts:
            model_version = (
                "cl-nagoya/ruri-v3-70m"
                if lang == "ja"
                else "sentence-transformers/all-MiniLM-L6-v2"
            )
            return [], model_version

        if lang == "ja":
            model = self.similarity_model_ja
            model_version = "cl-nagoya/ruri-v3-70m"
            prefix = "検索クエリ: " if is_query else "検索文書: "
            processed_texts = [prefix + t for t in texts]
        else:
            model = self.similarity_model_en
            model_version = "sentence-transformers/all-MiniLM-L6-v2"
            processed_texts = texts

        embeddings = model.encode(
            processed_texts,
            normalize_embeddings=True,
        )
        return embeddings.tolist(), model_version

    def generate_tts_wav(
        self,
        text: str | list[str],
        voice: str = "af_heart",
    ) -> bytes | list[bytes]:
        """Generate WAV audio bytes from input text (str or list of str) using Kokoro TTS model."""
        if not text:
            return [] if isinstance(text, list) else b""

        pipeline = (
            self.tts_pipeline_jp
            if voice.startswith("j")
            else self.tts_pipeline_en
        )
        generator = pipeline(text, voice=voice)
        audio_files = []
        for _, _, audio in generator:
            buffer = io.BytesIO()
            sf.write(buffer, audio, 24000, format="WAV")
            audio_files.append(buffer.getvalue())

        if isinstance(text, list):
            return audio_files
        return audio_files[0] if audio_files else b""

    def analyze_phoneme(
        self,
        target_text: str,
        learner_text: str,
        lang: str = "en",
    ) -> PhonemeAnalysisResponse:
        if lang == "ja":
            teacher_phonemes = "".join(
                [item["hepburn"] for item in self.kks.convert(target_text)]
            ).lower()
            learner_phonemes = "".join(
                [item["hepburn"] for item in self.kks.convert(learner_text)]
            ).lower()
            # Clean punctuation and whitespace
            # so punctuation does not unfairly penalize pronunciation accuracy
            teacher_phonemes = re.sub(r"[\s\W_]+", "", teacher_phonemes)
            learner_phonemes = re.sub(r"[\s\W_]+", "", learner_phonemes)

            logger.info(
                f"Japanese phonemes: teacher='{teacher_phonemes}', learner='{learner_phonemes}'"
            )
            return PhonemeAnalysisResponse(
                teacher_phonemes=teacher_phonemes,
                learner_phonemes=learner_phonemes,
                normalized_teacher_text=target_text,
                normalized_learner_text=learner_text,
            )

        sep = Separator(phone=" ", word="  ")
        normalized_teacher_text, normalized_learner_text = (
            normalize_for_pronunciation(target_text, learner_text)
        )
        teacher_phonemes = phonemize(normalized_teacher_text, separator=sep)
        learner_phonemes = phonemize(normalized_learner_text, separator=sep)
        logger.info(f"{normalized_teacher_text = }")
        logger.info(f"{normalized_learner_text = }")
        logger.info(f"{teacher_phonemes = }")
        logger.info(f"{learner_phonemes = }")
        return PhonemeAnalysisResponse(
            teacher_phonemes=teacher_phonemes,
            learner_phonemes=learner_phonemes,
            normalized_teacher_text=normalized_teacher_text,
            normalized_learner_text=normalized_learner_text,
        )

    def normalize_target_term(self, word: str) -> tuple[str, bool]:
        word = word.strip()

        # 1. Perfect match
        if self.dict_checker.check(word):
            return word, True

        # 2. Fix typos
        suggestions = self.dict_checker.suggest(word)
        if suggestions:
            matches = get_close_matches(word, suggestions, n=1, cutoff=0.7)
            if matches:
                return matches[0], True

        # 3. Not English
        return word, False

    def is_valid_english(self, text: str) -> bool:
        return self.dict_checker.check(text)

    def refined_spell_fix(self, sentence: str) -> str:
        words = sentence.split()
        corrected_words = []

        for word in words:
            # Clean the word (remove punctuation)
            clean_word = word.strip(".,!?;:()\"'")

            # Only process words that are strictly English characters
            # This will skip "Tôi", "tươi", or words with numbers/symbols
            if not re.fullmatch(r"[a-zA-Z]+", clean_word):
                corrected_words.append(word)
                continue

            lower_word = clean_word.lower()

            # If it's already a correct English word, keep it
            if self.dict_checker.check(lower_word):
                corrected_words.append(word)
                continue

            # Get suggestions for English-only typos
            suggestions = self.dict_checker.suggest(lower_word)

            if suggestions:
                # Filter suggestions, must be English letters only
                valid_suggestions = [
                    s for s in suggestions if re.fullmatch(r"[a-zA-Z]+", s)
                ]

                matches = get_close_matches(
                    lower_word, valid_suggestions, n=1, cutoff=0.8
                )

                if matches:
                    best_match = matches[0].lower()
                    # Match original capitalization
                    if word[0].isupper():
                        best_match = best_match.capitalize()
                    corrected_words.append(best_match)
                    continue

            # Fallback: Keep original
            corrected_words.append(word)

        return " ".join(corrected_words)

    def get_lenient_stems(self, text: str | list[str]) -> list[str]:
        """Uses aggressive Lancaster Stemmer to extract unique stems."""
        if not text:
            return []
        if isinstance(text, str):
            words = re.findall(r"\b\w+\b", text.lower())
        else:
            words = []
            for item in text:
                words.extend(re.findall(r"\b\w+\b", item.lower()))
        return list({self.stemmer.stem(word) for word in words})

    def lemmatize_to_set(self, text: str) -> list[str]:
        """Convert text into a list of normalized unique lemmas."""
        doc = self.nlp(text)
        lemmas = {token.lemma_.lower() for token in doc if token.is_alpha}
        return sorted(lemmas)

    def log_frequency(self, text: str, lang: str = "en") -> float:
        content_freq = word_frequency(text, lang)
        return math.log10(content_freq + 1e-9)

    def calculate_rarity(self, text: str, lang: str = "en") -> float:
        """
        Calculate lexical rarity score of a text.

        Returns:
            float in range [0, 1]
            Higher means less common / rarer.
        """
        log_freq = self.log_frequency(text, lang)
        return -log_freq / 9

    def calculate_batch_rarity(
        self, texts: list[str], lang: str = "en"
    ) -> list[float]:
        return [self.calculate_rarity(t, lang) for t in texts]


def normalize_currency(text: str) -> str:
    # "$5" -> "5 dollars"
    return re.sub(r"\$(\d+)", r"\1 dollars", text)


def extract_number_sequences(text: str):
    """
    Extract sequences like:
    - 6.30
    - 6:30
    - 630
    """
    return re.findall(r"\d+(?:[.:]\d+)?", text)


def to_digit_signature(num_str: str) -> str:
    """
    Convert:
    - "6.30" -> "630"
    - "6:30" -> "630"
    - "630"  -> "630"
    """
    return re.sub(r"[^\d]", "", num_str)


def replace_numbers_by_teacher(teacher_text: str, learner_text: str) -> str:
    teacher_nums = extract_number_sequences(teacher_text)

    for t_num in teacher_nums:
        t_sig = to_digit_signature(t_num)

        # Find matching number in learner text
        matches = re.finditer(r"\d+(?:[.:]\d+)?", learner_text)

        for match in matches:
            l_num = match.group()
            l_sig = to_digit_signature(l_num)

            # Match exact digit order
            if l_sig == t_sig:
                # Replace ONLY this occurrence
                learner_text = (
                    learner_text[: match.start()]
                    + t_num
                    + learner_text[match.end() :]
                )
                break  # move to next teacher number

    return learner_text


def normalize_for_pronunciation(teacher_text: str, learner_text: str):
    # --- Step 1: normalize currency ---
    teacher_text = normalize_currency(teacher_text)
    learner_text = normalize_currency(learner_text)

    # --- Step 2: align numbers ---
    learner_text = replace_numbers_by_teacher(teacher_text, learner_text)

    return teacher_text, learner_text


text_service = TextService()
