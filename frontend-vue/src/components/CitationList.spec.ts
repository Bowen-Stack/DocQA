import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import CitationList from './CitationList.vue';
import type { Citation, ContentWarning } from '../types/conversations';

const KNOWN_ID = '00000000-0000-0000-0000-0000000000a1';
const UNKNOWN_ID = '00000000-0000-0000-0000-0000000000ff';

function mountList(
  citations: Citation[],
  knownFileNames: Record<string, string | undefined> = {},
  extra: { warnings?: ContentWarning[]; idPrefix?: string } = {},
) {
  return mount(CitationList, {
    props: { citations, knownFileNames, ...extra },
    global: {
      stubs: {
        RouterLink: {
          props: ['to'],
          template: '<a :href="`/documents?documentId=${to.query.documentId}&chunkIndex=${to.query.chunkIndex}`"><slot /></a>',
        },
      },
    },
  });
}

describe('CitationList', () => {
  it('prefers the file name that came with the citation', () => {
    const wrapper = mountList(
      [{ documentId: KNOWN_ID, chunkIndex: 12, score: 0.87, snippet: '片段', fileName: '服务端名字.pdf' }],
      { [KNOWN_ID]: '列表名字.pdf' },
    );

    expect(wrapper.text()).toContain('服务端名字.pdf');
    expect(wrapper.text()).not.toContain('列表名字.pdf');
  });

  it('falls back to the loaded document list when the citation carries no name', () => {
    const wrapper = mountList(
      [{ documentId: KNOWN_ID, chunkIndex: 3, score: 0.5, snippet: '片段' }],
      { [KNOWN_ID]: '列表名字.pdf' },
    );

    expect(wrapper.text()).toContain('列表名字.pdf');
    expect(wrapper.text()).toContain('分块 3');
    expect(wrapper.text()).toContain('相关度 50.0%');
  });

  it('shows only the id prefix when neither the citation nor the list knows the document', () => {
    const wrapper = mountList([{ documentId: UNKNOWN_ID, chunkIndex: 0, score: 0, snippet: '片段' }], {});

    expect(wrapper.text()).toContain('文档 00000000');
    expect(wrapper.text()).not.toContain(UNKNOWN_ID);
  });

  it('renders an untrusted snippet and file name as escaped text, never as markup', () => {
    const wrapper = mountList([
      {
        documentId: KNOWN_ID,
        chunkIndex: 1,
        score: 1,
        snippet: '<img src=x onerror=alert(1)>',
        fileName: '<b>name</b>',
      },
    ]);

    expect(wrapper.text()).toContain('<img src=x onerror=alert(1)>');
    expect(wrapper.find('img').exists()).toBe(false);
    expect(wrapper.find('b').exists()).toBe(false);
  });

  it('says so when the answer came back without any citation', () => {
    const wrapper = mountList([]);

    expect(wrapper.find('ol').exists()).toBe(false);
    expect(wrapper.text()).toBe('本次回答没有可用引用。');
  });

  it('names a zero score as lexical recall instead of a zero-percent relevance', () => {
    const wrapper = mountList([
      { documentId: KNOWN_ID, chunkIndex: 4, score: 0, snippet: '片段' },
      { documentId: KNOWN_ID, chunkIndex: 5, score: 0.62, snippet: '片段' },
    ]);

    expect(wrapper.text()).toContain('词法召回（向量未命中）');
    expect(wrapper.text()).toContain('相关度 62.0%');
    expect(wrapper.text()).not.toContain('相关度 0.0%');
  });

  it('states the relevance scale once for the whole block', () => {
    const wrapper = mountList([
      { documentId: KNOWN_ID, chunkIndex: 1, score: 0.9, snippet: '甲' },
      { documentId: UNKNOWN_ID, chunkIndex: 2, score: 0.4, snippet: '乙' },
    ]);
    const notes = wrapper.findAll('.citations > p').filter((node) => node.text().includes('相对得分'));

    expect(notes).toHaveLength(1);
  });

  it('drops the scale note when nothing carries a percentage', () => {
    const wrapper = mountList([{ documentId: KNOWN_ID, chunkIndex: 0, score: 0, snippet: '片段' }]);

    expect(wrapper.findAll('.citations > p')).toHaveLength(0);
  });

  it('links every frame to its source document for traceability', () => {
    const wrapper = mountList([
      { documentId: KNOWN_ID, chunkIndex: 3, score: 0.87, snippet: '片段' },
      { documentId: UNKNOWN_ID, chunkIndex: 0, score: 0, snippet: '片段' },
    ]);

    const frames = wrapper.findAll('.citations__frame');
    expect(frames).toHaveLength(2);
    expect(frames[0]?.attributes('href')).toBe(`/documents?documentId=${KNOWN_ID}&chunkIndex=3`);
    expect(frames[1]?.attributes('href')).toBe(`/documents?documentId=${UNKNOWN_ID}&chunkIndex=0`);
    expect(frames[0]?.text()).toContain('FRAME 01');
  });

  it('shows page or location when the backend provides it and carries it into the deep link', () => {
    const wrapper = mountList([
      { documentId: KNOWN_ID, chunkIndex: 2, score: 0.8, snippet: '片段', pageNo: 7 },
      { documentId: KNOWN_ID, chunkIndex: 3, score: 0.8, snippet: '片段', location: '第三章第二节' },
    ]);

    const frames = wrapper.findAll('.citations__frame');
    expect(frames[0]?.text()).toContain('第 7 页');
    expect(frames[1]?.text()).toContain('位置：第三章第二节');
  });

  it('highlights only the flagged citations and exposes categories and explanation on expand', () => {
    const wrapper = mountList(
      [
        { documentId: KNOWN_ID, chunkIndex: 1, score: 0.9, snippet: '正常片段' },
        { documentId: KNOWN_ID, chunkIndex: 2, score: 0.8, snippet: '被标记片段' },
      ],
      {},
      {
        idPrefix: 'row-key',
        warnings: [
          {
            level: 'WARN',
            citationIndexes: [2],
            categories: ['rule_override', 'fixed_output'],
            message: '占位说明文字',
          },
        ],
      },
    );

    const items = wrapper.findAll('li');
    expect(items[0]?.classes()).not.toContain('citations__item--flagged');
    expect(items[1]?.classes()).toContain('citations__item--flagged');
    const frames = wrapper.findAll('.citations__frame');
    expect(frames[1]?.attributes('id')).toBe('row-key-citation-2');
    expect(frames[0]?.classes()).not.toContain('citations__frame--flagged');
    expect(frames[1]?.classes()).toContain('citations__frame--flagged');

    const warning = wrapper.get('[data-testid="citation-warning"]');
    expect(warning.find('summary').text()).toContain('疑似指令性内容');
    expect(warning.text()).toContain('要求忽略或覆盖规则');
    expect(warning.text()).toContain('要求固定输出或口令');
    expect(warning.text()).toContain('占位说明文字');
  });

  it('uses the strong highlight style for a strong warning', () => {
    const wrapper = mountList(
      [{ documentId: KNOWN_ID, chunkIndex: 1, score: 0.9, snippet: '片段' }],
      {},
      {
        warnings: [
          {
            level: 'STRONG',
            citationIndexes: [1],
            categories: ['role_change'],
            message: '占位说明文字',
          },
        ],
      },
    );

    expect(wrapper.find('.citations__frame--strong').exists()).toBe(true);
  });
});
