from dataclasses import dataclass
from typing import Optional, TypeVar
from datetime import datetime
import re
import time
import tiktoken
from openai import OpenAI, RateLimitError, APIStatusError, APIConnectionError, APITimeoutError
from loguru import logger
import json
RawPaperItem = TypeVar('RawPaperItem')

# 限流/网络类错误的重试参数：最多 4 次尝试，间隔 5s、15s、45s（单个请求最坏等 65s）。
# 服务商通道偶发 429，调用方对失败会兜底成原文摘要，所以值得重试；
# 但间隔不能太长：18 篇 × 2 次调用，若每次都等 225s，一次运行会被拖到一个多小时。
_LLM_MAX_ATTEMPTS = 4
_LLM_RETRY_WAITS = (5, 15, 45)


def _request_llm_once(openai_client: OpenAI, llm_params: dict, messages: list[dict]) -> str:
    api_mode = llm_params.get("api_mode", "chat_completion")
    generation_kwargs = dict(llm_params.get("generation_kwargs", {}))

    if api_mode == "chat_completion":
        response = openai_client.chat.completions.create(
            messages=messages,
            **generation_kwargs,
        )
        return response.choices[0].message.content

    if api_mode == "response":
        max_tokens = generation_kwargs.pop("max_tokens", None)
        if max_tokens is not None and "max_output_tokens" not in generation_kwargs:
            generation_kwargs["max_output_tokens"] = max_tokens
        response = openai_client.responses.create(
            input=messages,
            **generation_kwargs,
        )
        return response.output_text

    raise ValueError(
        f"Unsupported llm.api_mode: {api_mode}. "
        "Expected 'chat_completion' or 'response'."
    )


def _request_llm(openai_client: OpenAI, llm_params: dict, messages: list[dict]) -> str:
    for attempt in range(1, _LLM_MAX_ATTEMPTS + 1):
        try:
            return _request_llm_once(openai_client, llm_params, messages)
        except (RateLimitError, APIStatusError, APIConnectionError, APITimeoutError) as e:
            # 额度类 429（quota_exceeded）是账户级硬限制，等再久也不会恢复。
            # 继续重试只会白烧 4 次请求和 65 秒，额度紧张时等于自己把额度烧光。
            if "quota" in str(e).lower():
                raise
            # 4xx（鉴权、参数、模型名等）重试也无济于事，只有 429 和 5xx 才等
            if isinstance(e, APIStatusError) and e.status_code < 500 and not isinstance(e, RateLimitError):
                raise
            if attempt == _LLM_MAX_ATTEMPTS:
                raise
            wait = _LLM_RETRY_WAITS[min(attempt - 1, len(_LLM_RETRY_WAITS) - 1)]
            logger.warning(
                f"LLM request hit {type(e).__name__} "
                f"(attempt {attempt}/{_LLM_MAX_ATTEMPTS}), retrying in {wait}s"
            )
            time.sleep(wait)
    raise RuntimeError("unreachable")


@dataclass
class Paper:
    source: str
    title: str
    authors: list[str]
    abstract: str
    url: str
    pdf_url: Optional[str] = None
    full_text: Optional[str] = None
    tldr: Optional[str] = None
    affiliations: Optional[list[str]] = None
    score: Optional[float] = None
    venue: Optional[str] = None
    topic: Optional[str] = None
    # 生成失败时为 True：调用方据此统计降级比例，避免「整批模型失效」被静默吞掉
    tldr_failed: bool = False

    def _generate_tldr_with_llm(self, openai_client:OpenAI,llm_params:dict) -> str:
        lang = llm_params.get('language', 'English')
        prompt = f"Given the following information of a paper, generate a one-sentence TLDR summary in {lang}:\n\n"
        if self.title:
            prompt += f"Title:\n {self.title}\n\n"

        if self.abstract:
            prompt += f"Abstract: {self.abstract}\n\n"

        if self.full_text:
            prompt += f"Preview of main content:\n {self.full_text}\n\n"

        if not self.full_text and not self.abstract:
            logger.warning(f"Neither full text nor abstract is provided for {self.url}")
            return "Failed to generate TLDR. Neither full text nor abstract is provided"
        
        # use gpt-4o tokenizer for estimation
        enc = tiktoken.encoding_for_model("gpt-4o")
        prompt_tokens = enc.encode(prompt)
        prompt_tokens = prompt_tokens[:4000]  # truncate to 4000 tokens
        prompt = enc.decode(prompt_tokens)
        
        tldr = _request_llm(
            openai_client,
            llm_params,
            [
                {
                    "role": "system",
                    "content": f"You are an assistant who perfectly summarizes scientific paper, and gives the core idea of the paper to the user. Your answer should be in {lang}.",
                },
                {"role": "user", "content": prompt},
            ],
        )
        return tldr
    
    def generate_tldr(self, openai_client:OpenAI,llm_params:dict) -> str:
        try:
            tldr = self._generate_tldr_with_llm(openai_client,llm_params)
            self.tldr = tldr
            self.tldr_failed = False
            return tldr
        except Exception as e:
            logger.warning(f"Failed to generate tldr of {self.url}: {e}")
            self.tldr_failed = True
            tldr = self.abstract
            self.tldr = tldr
            return tldr

    def _generate_affiliations_with_llm(self, openai_client:OpenAI,llm_params:dict) -> Optional[list[str]]:
        if self.full_text is not None:
            prompt = f"Given the beginning of a paper, extract the affiliations of the authors in a python list format, which is sorted by the author order. If there is no affiliation found, return an empty list '[]':\n\n{self.full_text}"
            # use gpt-4o tokenizer for estimation
            enc = tiktoken.encoding_for_model("gpt-4o")
            prompt_tokens = enc.encode(prompt)
            prompt_tokens = prompt_tokens[:2000]  # truncate to 2000 tokens
            prompt = enc.decode(prompt_tokens)
            affiliations = _request_llm(
                openai_client,
                llm_params,
                [
                    {
                        "role": "system",
                        "content": "You are an assistant who perfectly extracts affiliations of authors from a paper. You should return a python list of affiliations sorted by the author order, like [\"TsingHua University\",\"Peking University\"]. If an affiliation is consisted of multi-level affiliations, like 'Department of Computer Science, TsingHua University', you should return the top-level affiliation 'TsingHua University' only. Do not contain duplicated affiliations. If there is no affiliation found, you should return an empty list [ ]. You should only return the final list of affiliations, and do not return any intermediate results.",
                    },
                    {"role": "user", "content": prompt},
                ],
            )

            affiliations = re.search(r'\[.*?\]', affiliations, flags=re.DOTALL).group(0)
            affiliations = json.loads(affiliations)
            affiliations = list(set(affiliations))
            affiliations = [str(a) for a in affiliations]

            return affiliations
    
    def generate_affiliations(self, openai_client:OpenAI,llm_params:dict) -> Optional[list[str]]:
        try:
            affiliations = self._generate_affiliations_with_llm(openai_client,llm_params)
            self.affiliations = affiliations
            return affiliations
        except Exception as e:
            logger.warning(f"Failed to generate affiliations of {self.url}: {e}")
            self.affiliations = None
            return None
@dataclass
class CorpusPaper:
    title: str
    abstract: str
    added_date: datetime
    paths: list[str]