INSERT INTO public.employees (id, name, department)
VALUES
    (1, 'Asha', 'Sales'),
    (2, 'Ravi', 'Sales'),
    (3, 'Meera', 'Finance')
ON CONFLICT (id) DO NOTHING;