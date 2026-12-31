"""Arabic answers for the simulator, used when the context asks for Arabic output.

Same structure as the English simulator (so the same validation applies); text in Modern Standard Arabic.
"""
import re

AR_STOPWORDS = set("""من في على إلى الى عن مع هذا هذه ذلك التي الذي الذين أن إن أو و ثم كل بعد قبل عند حتى لا لم لن قد كما
دقيقة دقائق ساعة ساعات يوم أيام أسبوع شهر يتم يمكن يجب بين خلال حيث عبر دون غير أي كيف ماذا لماذا هل ما لكل لدى لها له بها به منها منه فيها فيه عليها عليه
إلا أيضا أيضاً بشكل كان كانت يكون تكون وقد وفي ومن وعلى بعض جميع أكثر أقل نظام منصة بوابة تطبيق مشروع جديد""".split())
AR_VERBS = set("""يقدم يقدمون يطلب يطلبون يوافق يوافقون يرفض يرفضون يرفع يرفعون يحصل يحصلون يدير يديرون يعرض يستطيع يقوم يقومون
يرى يحجز يحجزون تحجز يدفع يدفعون يسجل يسجلون يختار يختارون يرى يتابع يتابعون يستخدم يستخدمون يضيف يحدد يراجع يراجعون يتلقى يتلقون يصل يصلون يقلل تقلل تُخصم يخصم تخصم يُخصم ترسل يرسل""".split())
# Surface forms (singular, plural, with/without "ال") -> the role name used in stories.
ROLE_FORMS = {}
for singular, forms in {
    "موظف": ["الموظفين", "الموظفون", "الموظف", "موظفين", "موظفون", "موظف"],
    "مدير": ["المديرين", "المديرون", "المدراء", "المدير", "مدير"],
    "متعلم": ["المتعلمين", "المتعلمون", "المتعلم", "متعلم"], "طالب": ["الطلاب", "الطالب", "طالب"],
    "معلم": ["المعلمين", "المعلمون", "المعلم", "معلم"], "مدرب": ["المدربين", "المدربون", "المدرب", "مدرب"],
    "عميل": ["العملاء", "العميل", "عميل"], "مشرف": ["المشرفين", "المشرفون", "المشرف", "مشرف"],
    "مريض": ["المرضى", "المريض", "مريض"], "طبيب": ["الأطباء", "الطبيب", "طبيب"],
    "منسق": ["المنسقين", "المنسقون", "منسقو", "المنسق", "منسق"],
    "موظف الموارد البشرية": ["الموارد البشرية"],
    "مستخدم": ["المستخدمين", "المستخدمون", "المستخدم", "مستخدم"],
}.items():
    for form in forms:
        ROLE_FORMS[form] = singular
AR_ROLES = list(ROLE_FORMS)


def is_arabic(ctx: str) -> bool:
    return ctx.startswith("# Output language: Arabic")


def _base(word: str) -> str:
    word = re.sub(r"^(وال|بال|لل|فال|كال)", "ال", word)
    return word[2:] if word.startswith("ال") and len(word) > 4 else word


def keywords(text: str, limit: int = 3) -> list[str]:
    words = [_base(w) for w in re.findall(r"[ء-ي]{3,}", text)]
    words = [w for w in words if w not in AR_STOPWORDS and w not in AR_VERBS and not any(w in r for r in AR_ROLES)]
    ranked: list[str] = []
    for w in sorted(words, key=lambda w: (-words.count(w), words.index(w))):
        if w not in ranked:
            ranked.append(w)
    return ranked[:limit] or ["الخدمة"]


def role(text: str) -> str:
    """The first role mentioned in the text ("مستخدم" is only a fallback)."""
    found = [(text.find(form), -len(form), name) for form, name in ROLE_FORMS.items() if form in text and name != "مستخدم"]
    return min(found)[2] if found else "مستخدم"


def product_owner(key: str, title: str, description: str, feedback: str) -> dict:
    r = role(f"{title} {description}")
    main = keywords(f"{title} {title} {description}")
    stories = [
        {"ref": "S1", "title": title, "as_a": r, "i_want": f"أن أُنجز: {title}", "so_that": "أنهي عملي دون الحاجة إلى مساعدة",
         "priority": "must", "acceptance_criteria": [f"بافتراض أنني {r} مسجل الدخول، عندما أُنجز «{title}»، يُحفظ الطلب وتظهر رسالة تأكيد",
                                                     "بافتراض إدخال بيانات غير صحيحة، عندما أرسل النموذج، تظهر لي الحقول التي يجب تصحيحها"]},
        {"ref": "S2", "title": f"التعامل مع الأخطاء في {main[0]}", "as_a": r, "i_want": f"رسائل واضحة وإمكانية الاستئناف عند فشل عمليات {main[0]}",
         "so_that": "لا أفقد عملي ولا أتوقف", "priority": "should",
         "acceptance_criteria": [f"بافتراض حدوث خطأ أثناء التعامل مع {main[0]}، عندما يقع، يُحفظ تقدمي وأستطيع إعادة المحاولة"]},
    ]
    if len(description) > 160:
        stories.append({"ref": "S3", "title": f"سجل {main[0]}", "as_a": r, "i_want": f"الاطلاع على سجل نشاط {main[0]}",
                        "so_that": "أتحقق مما حدث", "priority": "could",
                        "acceptance_criteria": ["بافتراض وجود نشاط سابق، عندما أفتح السجل، تظهر العناصر من الأحدث إلى الأقدم"]})
    return {
        "summary": f"[تحليل محاكى] {title}. {description[:300]}",
        "goals": [f"تمكين {r} من إنجاز «{title}» بموثوقية", "تقليل طلبات الدعم"] + ([f"معالجة ملاحظات المالك: {feedback[:200]}"] if feedback else []),
        "features": [{"ref": "F1", "title": title, "description": description or title,
                      "business_value": f"تحسين تجربة {r} في {main[0]}", "priority": "must", "stories": stories}],
        "concepts": [{"name": w, "definition": f"مصطلح من المتطلب {key}: {w} الذي يتعامل معه {r}"} for w in main[:2]]
                    + [{"name": r, "definition": f"الشخص الذي يستخدم هذه الميزة ({r})"}],
        "open_questions": requirement_questions(key, title, description, main, r),
    }


def _clause(description: str) -> str:
    """The first clause of the description, to ask about what it means exactly."""
    import re
    first = re.split(r"[.،,؛;\n]", description.strip(), maxsplit=1)[0].strip()
    return first[:80] if len(first) > 12 else ""


def requirement_questions(key: str, title: str, description: str, main: list[str], r: str) -> list[str]:
    """Simulated questions about this requirement only: its key, its title and its own words."""
    items = [f"[محاكاة] {key} «{title}»: ما الحدود التي تنطبق على {main[0]} في هذا المتطلب (الحجم، العدد، الوقت)؟",
             f"[محاكاة] {key} «{title}»: من يجب إشعاره غير {r} عند إنجاز «{title}»؟"]
    if _clause(description) and _clause(description) != title:
        items.append(f"[محاكاة] {key}: ما المقصود بالضبط بـ «{_clause(description)}»، ومتى يُعدّ منجزاً؟")
    return items


def business_analyst(po: dict, refs: list[str], related: list[dict], key: str = "") -> dict:
    main = po["features"][0]["title"]
    return {
        "business_rules": [{"ref": "BR1", "story_refs": refs[:1], "rule": "لا يعدّل الطلب إلا صاحبه أو من يملك صلاحية اعتماده"},
                           {"ref": "BR2", "story_refs": refs[1:2] or refs[:1], "rule": "يُسجَّل كل خطأ برقم مرجعي يستطيع المستخدم ذكره للدعم"}],
        "edge_cases": [{"story_ref": refs[0], "scenario": "إرسال الطلب نفسه مرتين", "expected_behavior": "يُعالَج مرة واحدة فقط"},
                       {"story_ref": refs[-1], "scenario": "انقطاع الاتصال أثناء العملية", "expected_behavior": "يُحفظ التقدم ويستطيع المستخدم الاستئناف"}],
        "gaps": [{"description": f"مدة الاحتفاظ ببيانات «{main}» غير محددة",
                  "question_for_owner": f"[محاكاة] {key} «{main}»: كم مدة الاحتفاظ بسجلات «{main}»؟"}],
        "additional_acceptance_criteria": [{"story_ref": refs[0], "criterion": "تكتمل العملية خلال ثانيتين في 95% من الطلبات"}],
        "related_requirements": related,
        "concepts": [{"name": "سجل التدقيق", "definition": "قيد يوضح من فعل ماذا ومتى"}],
    }


def ux_designer(stories: list[dict]) -> dict:
    specs = []
    for s in stories:
        screen = f"شاشة {s['title']}"
        specs.append({
            "story_ref": s["ref"], "user_flow": [f"يفتح {s['as_a']} {screen}", f"يُنجز: {s['i_want']}", "يرى رسالة التأكيد"],
            "screens": [{"name": screen, "purpose": s["i_want"], "key_elements": ["زر الإجراء الرئيسي", "رسالة الحالة", "رابط المساعدة"]}],
            "states": [{"state": "empty", "behavior": "يشرح ما يجب فعله أولاً مع إجراء رئيسي واحد"},
                       {"state": "loading", "behavior": "عناصر تحميل مؤقتة مع تعطيل الزر الرئيسي"},
                       {"state": "error", "behavior": "رسالة داخل الصفحة مع زر إعادة المحاولة دون فقدان البيانات المدخلة"},
                       {"state": "success", "behavior": "رسالة تأكيد تُقرأ لقارئ الشاشة"}],
            "accessibility": ["كل الإجراءات متاحة بلوحة المفاتيح مع إبراز واضح للتركيز", "تغييرات الحالة تُعلن عبر aria-live",
                              "تباين النص لا يقل عن 4.5:1", "الواجهة من اليمين إلى اليسار (dir=rtl)"],
            "microcopy": [{"element": "الزر الرئيسي", "text": "متابعة"},
                          {"element": "رسالة الخطأ", "text": "حدث خطأ. حفظنا عملك، حاول مرة أخرى."}],
            "ux_acceptance_criteria": [f"الإجراء الرئيسي في {screen} ظاهر دون تمرير على شاشة بعرض 360 بكسل",
                                       "كل رسالة خطأ توضح ما حدث وما الخطوة التالية"],
            "usability_risks": ["قد لا يلاحظ المستخدم الحفظ التلقائي"],
        })
    return {"personas": [{"name": f"{stories[0]['as_a']} مشغول", "needs": ["إنجاز سريع", "حالة واضحة في كل خطوة"]}],
            "design_principles": ["إجراء رئيسي واحد في كل شاشة", "لا نفقد ما أدخله المستخدم أبداً"], "story_specs": specs}


def solution_architect(refs: list[str]) -> dict:
    return {
        "components": [{"name": "خدمة الطلبات", "kind": "backend", "responsibility": "قواعد العمل وتخزين الطلبات"},
                       {"name": "واجهة المستخدم", "kind": "frontend", "responsibility": "الشاشات حسب مواصفة تجربة المستخدم"},
                       {"name": "سجل التدقيق", "kind": "data", "responsibility": "قيود تدقيق لا تُعدَّل"}],
        "api_endpoints": [{"method": "POST", "path": "/requests", "purpose": "إنشاء طلب", "story_refs": refs[:1]},
                          {"method": "GET", "path": "/requests/{id}", "purpose": "عرض طلب", "story_refs": refs[:1]},
                          {"method": "POST", "path": "/requests/{id}/retry", "purpose": "إعادة محاولة عملية فاشلة", "story_refs": refs[1:2] or refs[:1]}],
        "data_entities": [{"name": "Request", "fields": ["id", "owner_id", "status", "created_at", "updated_at"], "story_refs": refs},
                          {"name": "AuditEntry", "fields": ["id", "actor_id", "action", "created_at"], "story_refs": refs[1:2] or refs[:1]}],
        "technical_risks": [{"risk": "تكرار الإرسال", "mitigation": "مفتاح عدم التكرار (Idempotency key) في الإنشاء وإعادة المحاولة"}],
        "decisions": [{"decision": "نقاط REST لكل مورد", "rationale": "تتوافق مع نمط الـ API الحالي"}],
    }


def qa_tester(stories: list[dict]) -> dict:
    scenarios = []
    for s in stories:
        scenarios += [{"story_ref": s["ref"], "title": f"{s['title']}: المسار الناجح", "type": "functional",
                       "steps": ["تسجيل الدخول", f"تنفيذ: {s['i_want']}", "ملاحظة النتيجة"], "expected_result": s["acceptance_criteria"][0]},
                      {"story_ref": s["ref"], "title": f"{s['title']}: لوحة المفاتيح فقط", "type": "accessibility",
                       "steps": ["استخدام لوحة المفاتيح فقط", "إكمال المسار"], "expected_result": "كل خطوة متاحة والتركيز ظاهر"}]
    scenarios.append({"story_ref": stories[-1]["ref"], "title": "إرسال مكرر", "type": "negative",
                      "steps": ["إرسال الطلب نفسه مرتين بسرعة"], "expected_result": "يُعالَج مرة واحدة وتظهر رسالة واضحة للمحاولة الثانية"})
    return {"test_scenarios": scenarios, "coverage_notes": ["معيار الأداء يحتاج بيئة اختبار حمل"]}


def scrum_master(stories: list[dict], feature_title: str) -> dict:
    tasks, n = [], 1
    for s in stories:
        b, f, t = f"T{n}", f"T{n + 1}", f"T{n + 2}"
        tasks += [{"ref": b, "story_ref": s["ref"], "title": f"واجهة برمجية: {s['title']}", "type": "backend",
                   "description": f"تنفيذ نقاط الـ API وقواعد العمل للقصة {s['ref']}", "acceptance_criteria": ["قواعد العمل مطبقة", "اختبارات الوحدة ناجحة"],
                   "estimate_points": 3, "depends_on": []},
                  {"ref": f, "story_ref": s["ref"], "title": f"شاشة: {s['title']}", "type": "frontend",
                   "description": f"بناء شاشة القصة {s['ref']} وحالاتها", "acceptance_criteria": ["تطابق الحالات والنصوص في مواصفة تجربة المستخدم", "تحقق معايير إمكانية الوصول"],
                   "estimate_points": 5, "depends_on": [b]},
                  {"ref": t, "story_ref": s["ref"], "title": f"اختبارات: {s['title']}", "type": "testing",
                   "description": f"أتمتة سيناريوهات اختبار القصة {s['ref']}", "acceptance_criteria": ["السيناريوهات تنجح في CI"],
                   "estimate_points": 2, "depends_on": [b, f]}]
        n += 3
    return {"tasks": tasks, "sprint_goal_suggestion": f"تسليم: {feature_title}", "delivery_risks": ["قد تغيّر الأسئلة المفتوحة النطاق"]}


def idea_analyst(p: dict, filled: int, gaps: list[str]) -> dict:
    labels = {"Problem statement": "وصف المشكلة", "Target users": "المستخدمون المستهدفون", "Goals": "الأهداف",
              "Usage examples": "أمثلة الاستخدام", "Constraints": "القيود", "Success metrics": "مؤشرات النجاح",
              "Benchmark links": "روابط المقارنة", "Images or mockups": "الصور أو النماذج"}
    users = [u.strip() for u in re.split(r"[,،;؛]", p["users"]) if u.strip()] or ["المستخدمون الرئيسيون (غير محددين)"]
    main = keywords(f"{p['name']} {p['idea']} {p['problem']}")[0]
    return {
        "summary": f"[تحليل فكرة محاكى] {p['name']}: {p['idea'][:400]}",
        "problem_statement": p["problem"] or f"غير مذكورة في الوصف؛ والمستنتج: يحتاج المستخدمون طريقة أفضل للتعامل مع {main}.",
        "value_proposition": f"جعل {main} أبسط وأكثر موثوقية لـ{users[0]}.",
        "target_segments": users[:4],
        "clarity_score": max(1, min(5, 1 + filled // 2)),
        "clarity_gaps": [f"لم يُذكر: {labels[g]}" for g in gaps],
        "assumptions": [{"assumption": f"يواجه {users[0]} مشكلة {main} بتكرار يكفي لتغيير عاداتهم", "risk": "high",
                         "how_to_validate": "مقابلة 5 مستخدمين مستهدفين قبل البناء"},
                        {"assumption": "يمكن تسليم النسخة الأولى ضمن القيود المذكورة", "risk": "medium",
                         "how_to_validate": "تقدير النسخة الأولى بعد أول تحليل للمتطلبات"}],
        "risks": [{"risk": "ضعف التبني", "likelihood": "medium", "mitigation": "تجربة أولى مع فريق واحد"},
                  {"risk": "توسع النطاق", "likelihood": "high", "mitigation": "تثبيت نطاق النسخة الأولى عند الاعتماد"}],
        "questions": [f"من يقرر نجاح {p['name']}؟"] + [f"هل يمكنك إضافة: {labels[g]}؟" for g in gaps[:3]],
    }


def market_researcher(p: dict) -> dict:
    similar = [{"name": title.strip() or url, "url": url, "kind": "benchmark_provided",
                "similarities": [f"يغطي الحاجة نفسها التي يغطيها {p['name']}"], "differences": ["يُحدَّد بعد مراجعة حقيقية"],
                "lessons": [f"راجِع طريقة البدء والتسعير فيه ({kind})"]} for kind, url, title in p["links"]]
    similar += [{"name": name, "url": "", "kind": "internal_project", "similarities": [f"كلمات مشتركة: {shared}"],
                 "differences": ["مشروع آخر على المنصة"], "lessons": ["أعد استخدام تحليله ومهاراته ومكوناته حيث تناسب"]}
                for name, score, shared, _ in p["internal"]]
    duplicate = any(float(score) >= 0.5 for _, score, _, _ in p["internal"])
    competitors = sum(1 for kind, _, _ in p["links"] if kind == "competitor")
    originality = "duplicate" if duplicate else "crowded" if competitors >= 3 else "differentiated" if similar else "novel"
    return {
        "similar_ideas": similar,
        "benchmark_reviews": [{"url": url, "takeaway": f"[محاكاة] قارن مساره الرئيسي بالنسخة الأولى من {p['name']}"} for _, url, _ in p["links"]],
        "market_gaps": ["[محاكاة] لم يُجرَ بحث في السوق؛ شغّل التحليل بنموذج حقيقي لاكتشاف الفجوات"],
        "differentiators": [f"مبني حول طريقة عمل {p['users'] or 'المستخدمين المستهدفين'}", "متطلبات وتجربة مستخدم قابلة للتتبع من اليوم الأول"],
        "originality": originality,
        "originality_rationale": f"[محاكاة] بناءً على {len(p['links'])} رابط أضفته و{len(p['internal'])} مشروع مشابه على المنصة فقط؛ دون بحث خارجي.",
    }


def product_strategist(p: dict, idea: dict, market: dict) -> dict:
    sources = p["must"] + p["goals"] or p["examples"] or [f"المسار الأساسي لـ{w}" for w in keywords(p["idea"])[:2]]
    features = [{"title": s.split(":")[0][:80].rstrip("."), "description": f"{s}. المستخدمون: {p['users'] or 'انظر الوصف'}.",
                 "priority": "must" if i == 0 else "should" if i < 3 else "could",
                 "rationale": "يثبت القيمة الأساسية أولاً" if i == 0 else "مطلوب لنسخة أولى قابلة للاستخدام"}
                for i, s in enumerate(dict.fromkeys(sources))][:10]
    if market.get("originality") == "duplicate":
        rec, why = "reconsider", "يوجد مشروع مشابه جداً على المنصة؛ الأفضل توسيعه بدلاً من بدء مشروع جديد."
    elif idea.get("clarity_score", 3) <= 2:
        rec, why = "refine", "الوصف غير كافٍ للتخطيط بثقة؛ أجب عن الأسئلة وأكمل الحقول الناقصة."
    else:
        rec, why = "proceed", "الوصف واضح بما يكفي للبدء بميزات النسخة الأولى أدناه."
    return {
        "vision": f"{p['name']} يمكّن {p['users'] or 'مستخدميه'} من: {sources[0]}.",
        "personas": [{"name": s, "needs": ["إنجاز العمل بسرعة", "معرفة الحالة في كل خطوة"]} for s in idea.get("target_segments", ["المستخدم الرئيسي"])[:3]],
        "mvp_in_scope": [f["title"] for f in features if f["priority"] != "could"],
        "mvp_out_of_scope": ["التكاملات خارج النسخة الأولى", "التحليلات المتقدمة"],
        "initial_features": features,
        "success_metrics": p["metrics"] or ["عدد المستخدمين النشطين أسبوعياً", "نسبة إكمال المهام"],
        "recommendation": rec, "recommendation_rationale": f"[محاكاة] {why}",
        "next_steps": ["اعتمد الفكرة لإنشاء المتطلبات الأولى", "حلّل متطلب الأولوية القصوى أولاً"],
    }
