-- Run privately as the database owner. Browser IDs rotate monthly.
SELECT * FROM wotr_private.monthly ORDER BY month DESC LIMIT 12;

-- Search terms can contain personal information. Review before sharing.
SELECT lower(query) AS term, road AS selected_road, count(*) AS searches
FROM wotr_private.events
WHERE ts >= now() - interval '30 days' AND event IN ('search', 'no_results')
GROUP BY 1, 2
ORDER BY searches DESC, term
LIMIT 25;
