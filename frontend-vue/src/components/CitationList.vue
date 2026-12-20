<script setup lang="ts">
import { computed } from 'vue';
import { RouterLink } from 'vue-router';
import type {
  Citation,
  ContentWarning,
  ContentWarningCategory,
  ContentWarningLevel,
} from '../types/conversations';
import {
  CITATION_LEXICAL_ONLY_LABEL,
  CITATION_SCORE_NOTE,
  CONTENT_WARNING_CATEGORY_LABELS,
  formatPercent,
} from '../utils/display';

const props = withDefaults(defineProps<{
  citations: Citation[];
  knownFileNames: Record<string, string | undefined>;
  warnings?: ContentWarning[];
  idPrefix?: string;
}>(), {
  warnings: () => [],
  idPrefix: '',
});

interface CitationWarning {
  level: ContentWarningLevel;
  categories: ContentWarningCategory[];
  message: string;
}

const warningByIndex = computed(() => {
  const map = new Map<number, CitationWarning>();
  for (const warning of props.warnings) {
    for (const index of warning.citationIndexes) {
      const existing = map.get(index);
      if (existing === undefined) {
        map.set(index, {
          level: warning.level,
          categories: [...warning.categories],
          message: warning.message,
        });
        continue;
      }
      if (warning.level === 'STRONG') {
        existing.level = 'STRONG';
      }
      for (const category of warning.categories) {
        if (!existing.categories.includes(category)) {
          existing.categories.push(category);
        }
      }
    }
  }
  return map;
});

function warningFor(index: number): CitationWarning | undefined {
  return warningByIndex.value.get(index);
}

function warningCategories(index: number): string {
  const warning = warningFor(index);
  return warning === undefined ? '' : warning.categories.map((category) => CONTENT_WARNING_CATEGORY_LABELS[category]).join('、');
}

function warningMessage(index: number): string {
  return warningFor(index)?.message ?? '';
}

/** 口径说明只在真的出现百分比时跟一次；全是词法召回时这句话无处可贴。 */
const showsPercent = computed(() => props.citations.some((citation) => citation.score !== 0));

/**
 * keyset 分页下引用完全可以指向当前页之外的文档，映射缺失是常态；
 * 三级回落后仍然只显示 ID 片段，不为此新增任何接口。
 */
function displayName(citation: Citation): string {
  const fallback = props.knownFileNames[citation.documentId];
  return citation.fileName ?? fallback ?? `文档 ${citation.documentId.slice(0, 8)}`;
}

function anchorId(index: number): string | undefined {
  return props.idPrefix === '' ? undefined : `${props.idPrefix}-citation-${index}`;
}

/** 引用深链带上片段定位信息；后端未提供页码/位置时只带 documentId 与 chunkIndex。 */
function citationTarget(citation: Citation) {
  const query: Record<string, string> = {
    documentId: citation.documentId,
    chunkIndex: String(citation.chunkIndex),
  };
  if (citation.pageNo !== undefined && citation.pageNo !== null) {
    query.pageNo = String(citation.pageNo);
  }
  if (citation.location !== undefined && citation.location !== null && citation.location.length > 0) {
    query.location = citation.location;
  }
  return { name: 'documents', query };
}
</script>

<template>
  <div class="citations">
    <p
      v-if="citations.length === 0"
      class="muted"
    >
      本次回答没有可用引用。
    </p>
    <ol v-else>
      <li
        v-for="(citation, index) in citations"
        :key="`${citation.documentId}-${citation.chunkIndex}`"
        :class="{ 'citations__item--flagged': warningFor(index + 1) !== undefined }"
      >
        <!-- 帧是证据的深链：落到 Documents 页对应文档行；文件名与片段一律文本插值。 -->
        <RouterLink
          :id="anchorId(index + 1)"
          class="citations__frame"
          :class="{
            'citations__frame--flagged': warningFor(index + 1) !== undefined,
            'citations__frame--strong': warningFor(index + 1)?.level === 'STRONG',
          }"
          :to="citationTarget(citation)"
        >
          <span class="citations__no">FRAME {{ String(index + 1).padStart(2, '0') }}</span>
          <p class="citations__snippet">
            {{ citation.snippet }}
          </p>
          <p class="citations__head">
            <span class="citations__name">{{ displayName(citation) }}</span>
            <span v-if="citation.pageNo !== undefined && citation.pageNo !== null">第 {{ citation.pageNo }} 页</span>
            <span v-else-if="citation.location">位置：{{ citation.location }}</span>
            <span>分块 {{ citation.chunkIndex }}</span>
            <!-- score 为 0 是「向量通道没匹配上」，不是「相关度 0%」。 -->
            <span v-if="citation.score === 0">{{ CITATION_LEXICAL_ONLY_LABEL }}</span>
            <span v-else>相关度 {{ formatPercent(citation.score) }}</span>
          </p>
        </RouterLink>
        <details
          v-if="warningFor(index + 1) !== undefined"
          class="citations__warning"
          data-testid="citation-warning"
        >
          <summary>疑似指令性内容 · 查看类别与说明</summary>
          <p class="citations__warning-cats">
            类别：{{ warningCategories(index + 1) }}
          </p>
          <p class="citations__warning-message">
            {{ warningMessage(index + 1) }}
          </p>
        </details>
      </li>
    </ol>
    <p
      v-if="showsPercent"
      class="muted"
    >
      {{ CITATION_SCORE_NOTE }}
    </p>
  </div>
</template>