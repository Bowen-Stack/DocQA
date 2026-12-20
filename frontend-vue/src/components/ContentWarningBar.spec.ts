import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import ContentWarningBar from './ContentWarningBar.vue';
import type { ContentWarning } from '../types/conversations';
import { CONTENT_WARNING_STRONG_LABEL, CONTENT_WARNING_TEXT } from '../utils/display';

function warning(overrides: Partial<ContentWarning> = {}): ContentWarning {
  return {
    level: 'WARN',
    citationIndexes: [1],
    categories: ['rule_override'],
    message: '占位提示文字',
    ...overrides,
  };
}

describe('ContentWarningBar', () => {
  it('renders nothing when there is no warning', () => {
    const wrapper = mount(ContentWarningBar, { props: { warnings: [] } });

    expect(wrapper.find('[data-testid="content-warning"]').exists()).toBe(false);
    expect(wrapper.text()).toBe('');
  });

  it('shows the advisory text and the involved citation indexes', () => {
    const wrapper = mount(ContentWarningBar, {
      props: { warnings: [warning({ citationIndexes: [2, 1] })] },
    });

    const bar = wrapper.get('[data-testid="content-warning"]');
    expect(bar.text()).toContain(CONTENT_WARNING_TEXT);
    expect(bar.text()).toContain('涉及引用');
    expect(bar.text()).toContain('FRAME 01');
    expect(bar.text()).toContain('FRAME 02');
  });

  it('marks a strong warning and emits locate when an index is clicked', async () => {
    const wrapper = mount(ContentWarningBar, {
      props: { warnings: [warning({ level: 'STRONG', citationIndexes: [1] })] },
    });

    expect(wrapper.find('.content-warning--strong').exists()).toBe(true);
    expect(wrapper.text()).toContain(CONTENT_WARNING_STRONG_LABEL);

    await wrapper.get('[data-testid="warning-citation-1"]').trigger('click');
    expect(wrapper.emitted('locate')).toEqual([[1]]);
  });
});