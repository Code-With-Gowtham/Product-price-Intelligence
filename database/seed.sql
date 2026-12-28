USE nexbuy;
-- The stores NEXBUY compares (the same list as PLATFORMS in backend/services/quickcommerce.py).
-- Clears out store names that earlier versions of this file added but NEXBUY never searched.
DELETE FROM platforms WHERE name NOT IN ('Amazon', 'Flipkart', 'BlinkIt', 'Zepto');
INSERT IGNORE INTO platforms (name, enabled) VALUES
('Amazon', TRUE), ('Flipkart', TRUE), ('BlinkIt', TRUE), ('Zepto', TRUE);
