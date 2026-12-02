export function getWorkHomeUi(language: string) {
  return language.startsWith("zh") ? {
    goals: {
      heading: "目标",
      description: "在对话中说明目标，拆解进度与子代理协作会自动同步到这里。",
      action: "去对话新建",
    },
    automations: {
      heading: "自动化",
      description: "仅在本机运行时按计划触发，错过的时间会在下次启动时补跑一次。",
    },
    connectors: {
      heading: "连接器",
      description: "在授权范围内连接外部应用与工具。",
    },
    employees: {
      heading: "员工",
      description: "为固定职责配置专属模型与日常安排。",
      action: "添加员工", role: "专业方向", roles: { cowork: "通用协作", ops: "运维支持", code: "编程开发" },
    },
  } : {
    goals: {
      heading: "Goals",
      description: "Describe a goal in conversation to track progress and subagents here.",
      action: "New goal in chat",
    },
    automations: {
      heading: "Automations",
      description: "Runs on schedule while kdna work is open; missed runs catch up next launch.",
    },
    connectors: {
      heading: "Connectors",
      description: "Connect apps and tools within the access you grant.",
    },
    employees: {
      heading: "Employees",
      description: "Configure specialized roles, model preferences, and routines.",
      action: "Add employee", role: "Specialty", roles: { cowork: "General collaboration", ops: "Operations support", code: "Software development" },
    },
  };
}
