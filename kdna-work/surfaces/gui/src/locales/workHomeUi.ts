export function getWorkHomeUi(language: string) {
  return language.startsWith("zh") ? {
    goals: {
      heading: "把要达成的结果，变成可跟进的目标",
      description: "在对话中说明目标，在这里查看进展、分工和需要你处理的问题。",
      action: "去 Work 设定目标",
    },
    automations: {
      heading: "让重复的工作，按计划推进",
      description: "设置要做的事和运行时间，让助手定期处理，在这里查看每次的结果。",
    },
    connectors: {
      heading: "把常用应用接入工作",
      description: "连接应用与工具，让助手在授权范围内查找信息、完成相关操作。",
    },
    employees: {
      heading: "让专业员工各司其职，持续推进工作",
      description: "为不同职责配置员工，在这里查看工作进展、日常安排和需要你处理的事项。",
      action: "添加员工", role: "专业方向", roles: { cowork: "通用协作", ops: "运维支持", code: "编程开发" },
    },
  } : {
    goals: {
      heading: "Turn the result you want into a goal you can follow",
      description: "Describe your goal in conversation. Follow its progress, responsibilities and the questions that need your attention here.",
      action: "Set a goal in Work",
    },
    automations: {
      heading: "Keep recurring work moving on schedule",
      description: "Set the work and its schedule, let the assistant handle each run, and review the results here.",
    },
    connectors: {
      heading: "Bring your everyday apps into your work",
      description: "Connect apps and tools so the assistant can find information and carry out actions within the access you grant.",
    },
    employees: {
      heading: "Give specialized employees a clear part in your work",
      description: "Set up employees for different responsibilities. Follow their progress, routines and the items that need your attention here.",
      action: "Add an employee", role: "Specialty", roles: { cowork: "General collaboration", ops: "Operations support", code: "Software development" },
    },
  };
}
