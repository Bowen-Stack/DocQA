<script setup lang="ts">
import { computed } from 'vue';
import BaseButton from './ui/BaseButton.vue';
import type { ContentWarning } from '../types/conversations';
import { CONTENT_WARNING_STRONG_LABEL, CONTENT_WARNING_TEXT } from '../utils/display';

const props = defineProps<{
  warnings: ContentWarning[];
}>();

const emit = defineEmits<{
  locate: [citationIndex: number];
}>();

const citationIndexes = computed(() =>
  [...new Set(props.warnings.flatMap((warning) => warning.citationIndexes))].sort((left, right) => left - right),
);
const hasStrong = computed(() => props.warnings.some((warning) => warning.level === 'STRONG'));
</script>

<template>
  <div
    v-if="warnings.length > 0"
    class="content-warning"
    :class="{ 'content-warning--strong': hasStrong }"
    data-testid="content-warning"
    aria-live="polite"
  >
    <p class="content-warning__text">
      {{ CONTENT_WARNING_TEXT }}
    </p>
    <p
      v-if="hasStrong"
      class="content-warning__strong"
    >
      {{ CONTENT_WARNING_STRONG_LABEL }}
    </p>
    <p class="content-warning__refs">
      <span>涉及引用：</span>
      <BaseButton
        v-for="index in citationIndexes"
        :key="index"
        variant="link"
        class="content-warning__link"
        :data-testid="`warning-citation-${index}`"
        @click="emit('locate', index)"
      >
        FRAME {{ String(index).padStart(2, '0') }}
      </BaseButton>
    </p>
  </div>
</template>