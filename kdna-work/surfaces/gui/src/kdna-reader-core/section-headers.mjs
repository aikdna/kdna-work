// Pure reading-section header resolver (KDNA Reader 0.3.7, Apache-2.0).
// Resolves kdna.reading-sections/1 extension entries, explicit section arrays, per-item section
// labels, and the whitepaper five-aspect fallback into 0-based catalog-index section headers.

export const READING_SECTIONS_EXTENSION_ID = 'extension:reading-sections';
export const READING_SECTIONS_DEFINITION = 'kdna.reading-sections/1';

export function unwrapSemanticValue(value) {
  if (!value || typeof value !== 'object') return value;
  if (
    value.kind === 'text' ||
    value.kind === 'number' ||
    value.kind === 'boolean' ||
    value.kind === 'null'
  ) {
    return value.value;
  }
  if (value.kind === 'list' && Array.isArray(value.items)) {
    return value.items.map(unwrapSemanticValue);
  }
  if (value.kind === 'record' && Array.isArray(value.fields)) {
    return Object.fromEntries(
      value.fields.map((field) => [field.name, unwrapSemanticValue(field.value)]),
    );
  }
  return value;
}

export function issueDepth(issue, catalogOrMap) {
  const catalogById =
    catalogOrMap instanceof Map
      ? catalogOrMap
      : new Map((Array.isArray(catalogOrMap) ? catalogOrMap : []).map((item) => [item.id, item]));
  let depth = 0;
  let cursor = issue?.parentRef;
  const seen = new Set([issue?.id]);
  while (cursor && catalogById.has(cursor) && !seen.has(cursor) && depth < 3) {
    seen.add(cursor);
    depth += 1;
    cursor = catalogById.get(cursor)?.parentRef;
  }
  return depth;
}

export function resolveSectionHeaders(asset, { judgment = null, whole = null } = {}) {
  const cat = Array.isArray(asset?.catalog) ? asset.catalog : [];
  if (cat.length < 2) return null;
  const catalogById = new Map(cat.map((item) => [item.id, item]));
  const byIndex = new Map();

  const extList = asset?.extensions || asset?.data?.assetDeclaration?.extensions;
  const extNode = Array.isArray(extList)
    ? extList.find(
        (entry) =>
          entry?.id === READING_SECTIONS_EXTENSION_ID ||
          entry?.definition === READING_SECTIONS_DEFINITION,
      )
    : null;
  const extVal = extNode ? unwrapSemanticValue(extNode.value) : null;
  const explicit =
    (Array.isArray(extVal?.sections) && extVal.sections.length ? extVal.sections : null) ||
    asset?.sections ||
    asset?.data?.assetDeclaration?.sections;

  if (Array.isArray(explicit) && explicit.length) {
    explicit.forEach((sec, idx) => {
      const title = typeof sec?.title === 'string' ? sec.title.trim() : '';
      const range = typeof sec?.range === 'string' ? sec.range.trim() : '';
      const ref =
        sec?.startJudgmentId ||
        sec?.start_judgment_ref ||
        sec?.judgmentIds?.[0] ||
        sec?.judgment_ids?.[0] ||
        sec?.judgment_refs?.[0];
      const pos =
        typeof sec?.startIndex === 'number'
          ? sec.startIndex
          : ref
            ? cat.findIndex((item) => item.id === ref)
            : -1;
      if (title && pos >= 0 && pos < cat.length && !byIndex.has(pos)) {
        byIndex.set(pos, { num: idx + 1, title, range });
      }
    });
    if (byIndex.size) return byIndex;
  }

  let lastGroup = '';
  cat.forEach((item, idx) => {
    const rawGroup = item?.section || item?.group || item?.sectionTitle;
    const group = typeof rawGroup === 'string' ? rawGroup.trim() : '';
    if (group && group !== lastGroup) {
      lastGroup = group;
      byIndex.set(idx, { num: byIndex.size + 1, title: group, range: '' });
    }
  });
  if (byIndex.size) return byIndex;
  if (cat.some((item) => item?.parentRef)) return null;

  const matPool = [
    ...(judgment?.materials || []),
    ...(judgment?.materialsUnattributed || []),
    ...(whole?.materialEntries || []).map((row) => row?.body?.assetEntry || row),
  ];
  const org = matPool.find(
    (material) =>
      material?.id === 'material:common-organization' && typeof material.statement === 'string',
  );
  if (!org) return null;

  let aspects = [];
  const zhMatch = /五个相连方面[：:]\s*([^。]+)/u.exec(org.statement);
  if (zhMatch) {
    aspects = zhMatch[1]
      .split(/[；、]/u)
      .map((part) => part.replace(/解释.*$/u, '').trim())
      .filter(Boolean);
  } else {
    const enMatch = /five (?:inter)?connected aspects[^:]*:\s*([^.]+)\./i.exec(org.statement);
    if (enMatch) {
      aspects = enMatch[1]
        .split(/;\s*(?:and\s+)?|,\s*(?:and\s+)?/i)
        .map((part) => part.replace(/\s+explains\b.*$/i, '').trim())
        .filter(Boolean);
    }
  }
  if (aspects.length < 2) return null;

  const knownAnchors = [
    'judgment:origins',
    'judgment:asset-quality',
    'judgment:formation-path',
    'judgment:skills-and-documents',
    'judgment:reader',
  ];
  if (aspects.length === 5 && knownAnchors.every((id) => catalogById.has(id))) {
    knownAnchors.forEach((id, k) => {
      const pos = cat.findIndex((item) => item.id === id);
      if (pos >= 0) byIndex.set(pos, { num: k + 1, title: aspects[k], range: '' });
    });
    return byIndex;
  }
  if (cat.length >= aspects.length * 2) {
    aspects.forEach((title, k) =>
      byIndex.set(Math.floor((k * cat.length) / aspects.length), { num: k + 1, title, range: '' }),
    );
    return byIndex;
  }
  return null;
}

export function formatSectionRange(startIndex, endIndex) {
  const start = String(startIndex + 1).padStart(2, '0');
  const end = String(endIndex + 1).padStart(2, '0');
  return startIndex === endIndex ? start : `${start}-${end}`;
}

export function listSectionRanges(asset, options = {}) {
  const cat = Array.isArray(asset?.catalog) ? asset.catalog : [];
  const headers = resolveSectionHeaders(asset, options);
  if (!headers || !headers.size || !cat.length) return [];
  const sorted = [...headers.entries()].sort((a, b) => a[0] - b[0]);
  return sorted.map(([startIndex, header], idx) => {
    const nextStart = idx + 1 < sorted.length ? sorted[idx + 1][0] : cat.length;
    const endIndex = Math.max(startIndex, nextStart - 1);
    const judgmentIds = cat.slice(startIndex, endIndex + 1).map((item) => item.id);
    return {
      num: header.num,
      title: header.title,
      range: header.range || formatSectionRange(startIndex, endIndex),
      startIndex,
      endIndex,
      judgmentIds,
    };
  });
}
