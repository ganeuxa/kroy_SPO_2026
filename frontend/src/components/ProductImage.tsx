// Фото хранятся в MinIO. Если imageUrl задан — показываем фото,
// иначе заглушку с первой буквой названия.
export default function ProductImage({
    name,
    imageUrl,
}: {
    name: string;
    imageKey?: string | null;
    imageUrl?: string | null;
}) {
    if (imageUrl) {
        return <img className="image-stub" src={imageUrl} alt={`Фото: ${name}`} />;
    }
    return (
        <div className="image-stub" aria-label={`Фото: ${name}`}>
            <span>{name.charAt(0)}</span>
        </div>
    );
}