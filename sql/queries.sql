-- PostgreSQL / psql 示例。先设置实际、已授权 owner UUID：
-- \set owner '00000000-0000-0000-0000-000000000000'
-- SQL 只是本地管理员查询示例；服务层应使用绑定参数而不是拼接字符串。

-- 适穿 18°C、老钱风亲和度 >= 70、成熟 >= 60、偏柔和、精致感 >= 75
SELECT item_id,name,type,maturity,visual_hardness,premium_look,temp_min_c,temp_max_c
FROM wardrobe_intel.catalog
WHERE owner_id=:'owner'::uuid
  AND NOT is_archived AND NOT needs_wash
  AND maturity>=60 AND visual_hardness<=40 AND premium_look>=75
  AND 18 BETWEEN temp_min_c AND temp_max_c
  AND EXISTS (
    SELECT 1
    FROM jsonb_array_elements(document #> '{profile,analysis,styles}') AS st(value)
    WHERE st.value->>'tag'='old_money'
      AND (st.value->>'affinity')::int>=70
      AND (st.value #>> '{evidence,confidence}')::numeric>=0.65
  )
ORDER BY premium_look DESC;

-- 待确认成分或洗标：不把猜测当确认。
SELECT item_id,name,document #> '{derived,review_flags}' AS flags
FROM wardrobe_intel.catalog
WHERE owner_id=:'owner'::uuid
  AND NOT is_archived
  AND (
      NOT COALESCE((document #>> '{profile,review,composition_verified}')::boolean,false)
      OR NOT COALESCE((document #>> '{profile,review,care_label_verified}')::boolean,false)
  );

-- 按建议收纳及真实储位检索。
SELECT item_id,name,
       document #>> '{profile,review,storage_location}' AS location,
       document #>> '{derived,storage_advice}' AS advice
FROM wardrobe_intel.catalog
WHERE owner_id=:'owner'::uuid AND NOT is_archived;

-- 所有历史版本（只取该 owner）
SELECT r.item_id,r.revision,r.profile_hash,r.approved_at
FROM wardrobe_intel.profile_revisions r
JOIN wardrobe_intel.catalog c ON c.item_id=r.item_id
WHERE c.owner_id=:'owner'::uuid
ORDER BY r.item_id,r.revision DESC;
