{{ 
    config(
        materialized='table', 
        tags=['static']
    ) 
}}
-- tags=['static'] indicates that this table is static and should only be built once

WITH date_spine AS (
    SELECT GENERATE_SERIES(
        '{{ var("date_spine_start_date") }}'::DATE,
        '{{ var("date_spine_end_date") }}'::DATE,
        INTERVAL '1 day'
    )::DATE AS full_date
)

SELECT
    TO_CHAR(full_date, 'YYYYMMDD')::INT AS date_key,
    full_date,
    EXTRACT(DAY FROM full_date)::INT AS day,
    EXTRACT(ISODOW FROM full_date)::INT AS day_of_week,
    TO_CHAR(full_date, 'FMDay') AS day_name, -- FMDay removes the padding spaces from the day name
    EXTRACT(WEEK FROM full_date)::INT AS week_of_year,
    EXTRACT(MONTH FROM full_date)::INT AS month,
    TO_CHAR(full_date, 'FMMonth') AS month_name,
    TO_CHAR(full_date, 'YYYYMM') AS year_month,
    EXTRACT(QUARTER FROM full_date)::INT AS quarter,
    TO_CHAR(full_date, 'YYYY') || 'Q' || EXTRACT(QUARTER FROM full_date)::INT AS year_quarter,
    EXTRACT(YEAR FROM full_date)::INT AS year,
    EXTRACT(ISODOW FROM full_date) IN (6, 7) AS is_weekend -- 6,7 mean Saturday and Sunday, ISODOW returns 1 for Monday and 7 for Sunday
FROM date_spine