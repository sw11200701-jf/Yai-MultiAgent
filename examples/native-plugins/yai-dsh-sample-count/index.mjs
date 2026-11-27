export const name = 'yai-dsh-sample-count';
export const inject = ['tools'];

export function apply(ctx) {
  ctx.tools.register({
    name: 'yai_sample_count',
    description: '统计样本编号总数、唯一编号数，列出重复编号。输入可用逗号、中文逗号或换行分隔。',
    parameters: {
      type: 'object',
      properties: { samples: { type: 'string', minLength: 1, maxLength: 4000 } },
      required: ['samples'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, text) => [{ type: 'text', text }],
    },
    async execute({ samples }) {
      if (typeof samples !== 'string' || samples.length > 4000) throw new Error('请输入不超过 4000 字的样本编号。');
      const ids = samples.split(/[,，\r\n]+/u).map(value => value.trim()).filter(Boolean);
      if (!ids.length) throw new Error('请至少输入一个样本编号。');
      const counts = new Map();
      for (const id of ids) counts.set(id, (counts.get(id) ?? 0) + 1);
      const repeated = [...counts].filter(([, count]) => count > 1).map(([id]) => id);
      return JSON.stringify({ submitted: ids.length, unique: counts.size, repeated });
    },
  });
}
